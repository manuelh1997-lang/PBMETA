import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
if (BASE_DIR / ".env").exists():
    load_dotenv(BASE_DIR / ".env")
elif (BASE_DIR / "API_META.env").exists():
    load_dotenv(BASE_DIR / "API_META.env")


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def has_audio_stream(input_path: Path, ffprobe_path: str = "ffprobe") -> bool:
    cmd = [
        ffprobe_path,
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=index",
        "-of",
        "csv=p=0",
        str(input_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    return bool(res.stdout.strip())


def limpiar_video(input_path: Path, output_dir: Path | None = None) -> Path:
    if not input_path.exists():
        raise FileNotFoundError(f"No se encontró el video: {input_path}")

    out_dir = output_dir or (BASE_DIR / "Limpios_VE")
    out_dir.mkdir(parents=True, exist_ok=True)
    output_path = out_dir / f"{input_path.stem}_limpio.mp4"

    ffmpeg_bin = os.getenv("FFMPEG_PATH", "ffmpeg")
    ffprobe_bin = "ffprobe" if ffmpeg_bin == "ffmpeg" else str(Path(ffmpeg_bin).with_name("ffprobe.exe"))

    vf_filter = (
        "scale=iw*1.04:ih*1.04:flags=lanczos,"
        "crop=iw/1.04:ih/1.04,"
        "eq=contrast=1.03:brightness=0.01:gamma=1.02:saturation=1.04,"
        "setpts=PTS/1.015"
    )

    cmd = [
        ffmpeg_bin,
        "-y",
        "-ss",
        "0.35",
        "-i",
        str(input_path),
        "-map_metadata",
        "-1",
        "-fflags",
        "+bitexact",
        "-vf",
        vf_filter,
    ]

    if has_audio_stream(input_path, ffprobe_bin):
        cmd.extend(["-af", "atempo=1.015", "-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.append("-an")

    cmd.extend([
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(output_path),
    ])

    print(f"Procesando: {input_path.name} -> {output_path}")
    subprocess.run(cmd, check=True)

    print(f"MD5 original: {md5_file(input_path)}")
    print(f"MD5 limpio:   {md5_file(output_path)}")
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Limpia videos con FFmpeg para evitar detección de duplicados.")
    parser.add_argument("video", help="Ruta del video original a limpiar")
    parser.add_argument("-o", "--output-dir", help="Carpeta de salida (por defecto: Limpios_VE)", default=None)
    args = parser.parse_args()

    out_dir = Path(args.output_dir) if args.output_dir else None
    try:
        limpiar_video(Path(args.video), out_dir)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
