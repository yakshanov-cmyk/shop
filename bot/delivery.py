"""Application-level send journal for private draft messages.

Persist intent before sending. If the result is unknown, stop automatic retries.
KV provides recovery across runs, not a transactional lock across regions.
"""
import hashlib


def send_once(api, sender, purpose, recipient, media=None):
    identity = f"{purpose}:{recipient}".encode()
    digest = hashlib.sha256(identity).hexdigest()[:40]
    claim_key, receipt_key = "claim:" + digest, "receipt:" + digest
    prior = api(f"/api/idraft?key={receipt_key}")
    if prior.get("receipt"):
        return {**prior["receipt"], "_reused": True}
    if not prior.get("missing"):
        raise RuntimeError("Delivery receipt lookup failed")
    claim = api(f"/api/idraft?key={claim_key}")
    if claim.get("key"):
        print("Delivery unconfirmed; automatic retry blocked", flush=True)
        raise RuntimeError("Private delivery requires receipt reconciliation")
    if not claim.get("missing"):
        raise RuntimeError("Delivery claim lookup failed")
    if not api("/api/idraft", {"key": claim_key, "state": "pending"}).get("ok"):
        raise RuntimeError("Could not save delivery claim")
    result = sender()
    if not isinstance(result, dict) or type(result.get("message_id")) is not int:
        raise RuntimeError("Missing Telegram receipt after sending")
    # copyMessage returns a message ID without a chat object.
    if "chat" in result and str(result["chat"].get("id")) != str(recipient):
        raise RuntimeError("Unexpected Telegram recipient")
    receipt = {"message_id": result["message_id"], "chat": {"id": recipient}}
    if media == "photo":
        receipt[media] = [{"file_id": result[media][-1]["file_id"]}]
    elif media == "video":
        receipt[media] = {"file_id": result[media]["file_id"]}
    if not api("/api/idraft", {"key": receipt_key, "state": "accepted", "receipt": receipt}).get("ok"):
        raise RuntimeError("Could not save Telegram delivery receipt")
    return receipt
