import argparse
import os
import sys
from pathlib import Path
from urllib.parse import quote

import boto3
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
if (BASE_DIR / ".env").exists():
    load_dotenv(BASE_DIR / ".env")
elif (BASE_DIR / "API_META.env").exists():
    load_dotenv(BASE_DIR / "API_META.env")


def upload_to_r2(file_path: Path) -> str:
    if not file_path.exists():
        raise FileNotFoundError(f"No se encontró el archivo: {file_path}")

    account_id = os.getenv("R2_ACCOUNT_ID", "").strip()
    access_key = os.getenv("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    bucket_name = os.getenv("R2_BUCKET_NAME", "").strip()
    public_base_url = os.getenv("R2_PUBLIC_BASE_URL", "").strip().rstrip("/")

    if not all([account_id, access_key, secret_key, bucket_name, public_base_url]):
        raise ValueError(
            "Faltan variables R2 en .env / API_META.env: "
            "R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME, R2_PUBLIC_BASE_URL"
        )

    s3 = boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )

    key = file_path.name
    print(f"Subiendo {file_path.name} a R2 ({bucket_name})...")
    s3.upload_file(
        str(file_path),
        bucket_name,
        key,
        ExtraArgs={"ContentType": "video/mp4"},
    )
    public_url = f"{public_base_url}/{quote(key)}"
    print(f"URL pública: {public_url}")
    return public_url


def main() -> None:
    parser = argparse.ArgumentParser(description="Sube un video limpio a Cloudflare R2 y devuelve su URL pública.")
    parser.add_argument("video", help="Ruta del video .mp4 a subir")
    args = parser.parse_args()

    try:
        upload_to_r2(Path(args.video))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
