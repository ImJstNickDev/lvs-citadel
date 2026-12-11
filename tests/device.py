"""A simulated LVS Sentinel: same request signing and reply checks as the real app."""
import base64
import json

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from citadel.protocol import b64u, signing_string, unb64u


class Device:
    def __init__(self, client, document: dict):
        self.client = client
        self.document = document
        self.instance_key = serialization.load_der_public_key(unb64u(document["instance_key"]))
        self.license = self.open(document["license"], "license")["license"]
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.seq = 0
        self.state_seq = 0
        self.unlock_secret = None

    def public_der(self) -> bytes:
        return self.key.public_key().public_bytes(serialization.Encoding.DER,
                                                  serialization.PublicFormat.SubjectPublicKeyInfo)

    def open(self, envelope: dict, kind: str) -> dict:
        raw = unb64u(envelope["p"])
        self.instance_key.verify(unb64u(envelope["s"]), raw, ec.ECDSA(hashes.SHA256()))   # raises if forged
        payload = json.loads(raw)
        assert payload["t"] == kind
        return payload

    def post(self, path: str, data: dict, seq: int | None = None, key=None):
        body = json.dumps(data).encode()
        seq = self.seq + 1 if seq is None else seq
        self.seq = max(self.seq, seq)
        sig = (key or self.key).sign(signing_string("POST", path, self.license, seq, body), ec.ECDSA(hashes.SHA256()))
        return self.client.post(path, content=body, headers={
            "Content-Type": "application/json", "X-LVS-License": self.license,
            "X-LVS-Seq": str(seq), "X-LVS-Signature": b64u(sig), "Origin": ""}), seq

    def activate(self, secret: str):
        r, seq = self.post("/api/v1/activate", {
            "license": self.license, "secret": secret, "device_key": b64u(self.public_der()),
            "device": {"serial": "TEST0001", "model": "TB-8505F", "sentinel": "0.1.0", "android": "14"}}, seq=1)
        if r.status_code == 200:
            p = self.open(r.json()["activation"], "activation")
            assert p["req"] == seq and p["license"] == self.license
            self.state_seq = p["seq"]
            self.unlock_secret = base64.urlsafe_b64decode(p["unlock_secret"] + "==")
        return r

    def checkin(self, status: dict | None = None, seq: int | None = None, extra: dict | None = None):
        body = {"status": status or {"battery": 80, "charging": True}, **(extra or {})}
        r, sent = self.post("/api/v1/checkin", body, seq=seq)
        if r.status_code == 200:
            p = self.open(r.json()["state"], "state")
            assert p["req"] == sent and p["seq"] >= self.state_seq
            self.state_seq = p["seq"]
            return r, p
        return r, None
