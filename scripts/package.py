"""Build the zip to send a CSM: the copy terminal without GitHub or Vercel access.

  python scripts/package.py      -> dist/cymate-copy-terminal.zip

Only files tracked by git go in (never .env*, .venv, .vercel, .data or runs), inside one folder the CSM unzips anywhere.
They double-click "Install on Windows.cmd" or "Install on Mac.command" once (it asks for the team database link, which you send them separately), then open the folder in
Claude Code and type /copy."""
import subprocess, sys, time, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "cymate-copy-terminal"
SKIP = (".env", ".vercel/", ".venv/", ".data/", "runs/", "dist/")


def main():
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    files = [f for f in files if not f.startswith(SKIP) and "/.env" not in f]
    out = ROOT / "dist" / f"{NAME}.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            data = (ROOT / f).read_bytes()
            zi = zipfile.ZipInfo(f"{NAME}/{f}", date_time=time.localtime()[:6])
            zi.compress_type, zi.create_system = zipfile.ZIP_DEFLATED, 3  # unix: the Mac keeps the file modes below
            if f.endswith((".command", ".sh")):  # Mac scripts: LF line endings and executable, or a double-click fails
                data = data.replace(b"\r\n", b"\n")
                zi.external_attr = 0o100755 << 16
            else:
                if f.endswith(".cmd"):  # Windows batch files want CRLF
                    data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                zi.external_attr = 0o100644 << 16
            z.writestr(zi, data)
    print(f"{out}  ({len(files)} files, {out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    sys.exit(main())
