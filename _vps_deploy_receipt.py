"""Deploy receipt logo fix to VPS and restart."""
import paramiko
from pathlib import Path

HOST = "vps120167.serveur-vps.net"
USER = "root"
PASSWORD = "Z4Y7e3J94"
APP = "/home/paisible/web/apibudig.capslockdev.com/public_html"
LOCAL = Path(__file__).resolve().parent

FILES = [
    ("payments/receipt.py", f"{APP}/payments/receipt.py"),
    ("payments/assets/logo.png", f"{APP}/payments/assets/logo.png"),
    ("payments/assets/brand_logo.png", f"{APP}/payments/assets/brand_logo.png"),
]

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(HOST, username=USER, password=PASSWORD, timeout=60)
sftp = client.open_sftp()

# Ensure assets dir
try:
    sftp.stat(f"{APP}/payments/assets")
except FileNotFoundError:
    sftp.mkdir(f"{APP}/payments/assets")

for rel, remote in FILES:
    local = LOCAL / rel
    if not local.is_file():
        print(f"SKIP missing {rel}")
        continue
    print(f"PUT {rel} -> {remote}")
    sftp.put(str(local), remote)

sftp.close()

REMOTE = f"""
set -e
chown -R paisible:www-data '{APP}/payments/receipt.py' '{APP}/payments/assets' || true
systemctl restart bujito_backend.service
sleep 2
systemctl is-active bujito_backend.service
ls -la '{APP}/payments/assets/logo.png' '{APP}/payments/assets/brand_logo.png'
"""
_, stdout, stderr = client.exec_command(REMOTE, timeout=120)
print(stdout.read().decode("utf-8", errors="replace"))
err = stderr.read().decode("utf-8", errors="replace")
if err.strip():
    print("STDERR:", err[-2000:])
code = stdout.channel.recv_exit_status()
client.close()
raise SystemExit(code)
