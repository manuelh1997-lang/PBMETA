import functools
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
COLA_PATH = BASE_DIR / "cola_reels.json"

if (BASE_DIR / ".env").exists():
    load_dotenv(BASE_DIR / ".env")
elif (BASE_DIR / "API_META.env").exists():
    load_dotenv(BASE_DIR / "API_META.env")

IG_USER_ID = os.getenv("IG_USER_ID", "").strip()
IG_ACCESS_TOKEN = os.getenv("IG_ACCESS_TOKEN", "").strip()
API_VERSION = os.getenv("IG_GRAPH_API_VERSION", "v21.0").strip()
R2_PUBLIC_BASE_URL = os.getenv("R2_PUBLIC_BASE_URL", "").strip().rstrip("/")
CLOUDFLARED_BIN = os.getenv("CLOUDFLARED_PATH", "cloudflared").strip()
LOCAL_TZ = ZoneInfo(os.getenv("TZ", "America/Argentina/Buenos_Aires"))


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def start_local_server(directory: Path) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(QuietHandler, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def start_cloudflared_tunnel(port: int, timeout: int = 30) -> tuple[subprocess.Popen, str]:
    proc = subprocess.Popen(
        [CLOUDFLARED_BIN, "tunnel", "--url", f"http://127.0.0.1:{port}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    pattern = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
    start_time = time.time()
    public_url = None

    while time.time() - start_time < timeout:
        if proc.poll() is not None:
            raise RuntimeError("cloudflared se cerró inesperadamente.")
        line = proc.stdout.readline()
        if not line:
            continue
        match = pattern.search(line)
        if match:
            public_url = match.group(0)
            break

    if not public_url:
        proc.terminate()
        raise TimeoutError("No se pudo obtener la URL pública de cloudflared.")

    return proc, public_url


def get_account_credentials(cuenta: str | None) -> tuple[str, str]:
    name = (cuenta or "poketbox").strip().lower()
    if name in {"poketbox", "poketbox.app", "default"}:
        uid, tok = IG_USER_ID, IG_ACCESS_TOKEN
        if not uid or not tok:
            raise ValueError("Faltan IG_USER_ID o IG_ACCESS_TOKEN para poketbox.")
        return uid, tok

    suffix = name.replace("@", "").replace(".", "_").upper()
    uid = os.getenv(f"IG_USER_ID_{suffix}", "").strip()
    tok = os.getenv(f"IG_ACCESS_TOKEN_{suffix}", "").strip()
    if not uid or not tok:
        raise ValueError(f"Faltan IG_USER_ID_{suffix} o IG_ACCESS_TOKEN_{suffix} para la cuenta '{cuenta}'.")
    return uid, tok


def create_reel_container(ig_user_id: str, access_token: str, video_url: str, caption: str) -> str:
    endpoint = f"https://graph.facebook.com/{API_VERSION}/{ig_user_id}/media"
    payload = {
        "media_type": "REELS",
        "video_url": video_url,
        "caption": caption,
        "share_to_feed": "true",
        "access_token": access_token,
    }
    resp = requests.post(endpoint, data=payload, timeout=30)
    data = resp.json()
    if not resp.ok or "id" not in data:
        raise RuntimeError(f"Error creando contenedor: {data}")
    return data["id"]


def wait_for_container(access_token: str, creation_id: str, max_wait: int = 300, interval: int = 8) -> None:
    endpoint = f"https://graph.facebook.com/{API_VERSION}/{creation_id}"
    params = {"fields": "status_code,status", "access_token": access_token}
    start = time.time()

    while time.time() - start < max_wait:
        resp = requests.get(endpoint, params=params, timeout=20)
        data = resp.json()
        status_code = data.get("status_code")
        print(f"Estado del contenedor {creation_id}: {status_code}")

        if status_code == "FINISHED":
            return
        if status_code in {"ERROR", "EXPIRED"}:
            raise RuntimeError(f"Procesamiento fallido en Meta: {data}")

        time.sleep(interval)

    raise TimeoutError(f"El contenedor {creation_id} superó el tiempo máximo de espera.")


def publish_reel(ig_user_id: str, access_token: str, creation_id: str) -> str:
    endpoint = f"https://graph.facebook.com/{API_VERSION}/{ig_user_id}/media_publish"
    payload = {
        "creation_id": creation_id,
        "access_token": access_token,
    }
    resp = requests.post(endpoint, data=payload, timeout=30)
    data = resp.json()
    if not resp.ok or "id" not in data:
        raise RuntimeError(f"Error publicando Reel: {data}")
    return data["id"]


def load_queue() -> list[dict]:
    if not COLA_PATH.exists():
        return []
    with COLA_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_queue(queue: list[dict]) -> None:
    with COLA_PATH.open("w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2, ensure_ascii=False)


def resolve_remote_url(item: dict) -> str | None:
    if item.get("video_url"):
        return item["video_url"].strip()
    if R2_PUBLIC_BASE_URL and item.get("video_path"):
        filename = Path(item["video_path"]).name
        return f"{R2_PUBLIC_BASE_URL}/{quote(filename)}"
    github_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if github_repo and item.get("video_path"):
        rel_path = Path(item["video_path"]).as_posix().lstrip("./")
        branch = os.getenv("GITHUB_REF_NAME", "main").strip() or "main"
        return f"https://raw.githubusercontent.com/{github_repo}/{branch}/{quote(rel_path)}"
    return None


def process_due_reels() -> None:
    queue = load_queue()
    if not queue:
        print("La cola está vacía.")
        return

    now = datetime.now(LOCAL_TZ).replace(tzinfo=None)
    due_items = [
        item for item in queue
        if not item.get("publicado", False)
        and datetime.strptime(item["fecha_programada"], "%Y-%m-%d %H:%M") <= now
    ]

    if not due_items:
        print("No hay Reels pendientes para publicar en este horario.")
        return

    needs_tunnel = any(resolve_remote_url(item) is None for item in due_items)
    httpd = None
    tunnel_proc = None
    public_base_url = None

    try:
        if needs_tunnel:
            httpd, port = start_local_server(BASE_DIR)
            tunnel_proc, public_base_url = start_cloudflared_tunnel(port)
            print(f"Túnel HTTPS local activo: {public_base_url}")

        for item in due_items:
            try:
                video_url = resolve_remote_url(item)
                if not video_url:
                    rel_video = Path(item["video_path"])
                    video_file = rel_video if rel_video.is_absolute() else (BASE_DIR / rel_video)
                    if not video_file.exists():
                        print(f"[SKIP] No existe el archivo: {video_file}")
                        continue
                    rel_url_path = video_file.relative_to(BASE_DIR).as_posix()
                    video_url = f"{public_base_url}/{quote(rel_url_path)}"

                cuenta = item.get("cuenta", "poketbox")
                ig_user_id, access_token = get_account_credentials(cuenta)
                print(f"Publicando {item.get('id', 'reel')} en @{cuenta} desde {video_url}...")
                creation_id = create_reel_container(ig_user_id, access_token, video_url, item.get("caption", ""))
                wait_for_container(access_token, creation_id)
                media_id = publish_reel(ig_user_id, access_token, creation_id)

                item["publicado"] = True
                item["media_id"] = media_id
                item["publicado_en"] = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S")
                save_queue(queue)
                print(f"[OK] Publicado con media_id={media_id}")
            except Exception as item_exc:
                print(f"[ERROR] Falló {item.get('id', 'reel')}: {item_exc}", file=sys.stderr)
    finally:
        if tunnel_proc is not None:
            tunnel_proc.terminate()
            tunnel_proc.wait(timeout=5)
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
            print("Servidor local y túnel cerrados.")


if __name__ == "__main__":
    try:
        process_due_reels()
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
