"""Reuse only the current day's delivery files. Never store plaintext in the shared cache."""
import json
import os
from pathlib import Path
import base64
import hashlib
from cryptography.fernet import Fernet
import sys


def snapshot(mode):
    report = Path("data/report/report.json")
    mail = Path(os.environ["KAIROS_PRIVATE_EMAIL_PATH"])
    sealed = Path("data/daily.enc")
    key = os.environ["SNAPSHOT_KEY"]
    if not key:
        raise ValueError("Missing encryption key")
    cipher = Fernet(base64.urlsafe_b64encode(
        hashlib.sha256(b"kairos-delivery-v1:" + key.encode()).digest()))
    if mode == "save":
        payload = json.dumps([report.read_text(), mail.read_text()]).encode()
        sealed.write_bytes(cipher.encrypt(payload))
    elif mode == "restore":
        body, email = json.loads(cipher.decrypt(sealed.read_bytes()))
        if any(json.loads(x)["run_date"] != os.environ["DAY"] for x in (body,email)):
            raise ValueError("Stale daily snapshot")
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(body)
        mail.write_text(email)
        print("Reusing daily report. Zero provider calls.")


if __name__ == "__main__":
    snapshot(sys.argv[1])
