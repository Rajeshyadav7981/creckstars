"""Verifies AdMob rewarded-ad server-side verification (SSV) callbacks.

AdMob signs the callback query string (everything before `&signature=`) with
ECDSA/SHA-256; the public keys are published by Google and rotate, so they are
cached and refetched when an unknown key id shows up.
"""
import base64
import time
from urllib.parse import parse_qs

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from src.app.api.config import ADMOB_SSV_KEYS_URL
from src.utils.http_client import get_http_client
from src.utils.logger import get_logger

logger = get_logger(__name__)

_KEYS_TTL_SECONDS = 24 * 3600
_MIN_REFETCH_SECONDS = 60
_keys: dict[str, object] = {}
_fetched_at = 0.0


async def _load_keys(force: bool = False) -> dict[str, object]:
    global _keys, _fetched_at
    age = time.monotonic() - _fetched_at
    if _keys and age < _KEYS_TTL_SECONDS and not (force and age > _MIN_REFETCH_SECONDS):
        return _keys
    resp = await get_http_client().get(ADMOB_SSV_KEYS_URL)
    resp.raise_for_status()
    _keys = {
        str(k["keyId"]): load_pem_public_key(k["pem"].encode())
        for k in resp.json().get("keys", [])
    }
    _fetched_at = time.monotonic()
    return _keys


def verify_with_key(public_key, message: bytes, signature: bytes) -> bool:
    try:
        public_key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False


async def verify_callback(query_string: bytes) -> dict | None:
    """Returns the decoded callback params when the signature is valid, else None."""
    marker = b"&signature="
    idx = query_string.find(marker)
    if idx <= 0:
        return None
    message = query_string[:idx]
    tail = parse_qs(query_string[idx + 1:].decode("utf-8", "ignore"))
    signature_b64 = (tail.get("signature") or [""])[0]
    key_id = (tail.get("key_id") or [""])[0]
    if not signature_b64 or not key_id:
        return None
    try:
        signature = base64.urlsafe_b64decode(signature_b64 + "=" * (-len(signature_b64) % 4))
        keys = await _load_keys()
        if key_id not in keys:
            keys = await _load_keys(force=True)
    except Exception as e:
        logger.error(f"AdMob SSV key/signature load failed: {e}")
        return None
    public_key = keys.get(key_id)
    if public_key is None or not verify_with_key(public_key, message, signature):
        return None
    return {k: v[0] for k, v in parse_qs(message.decode("utf-8", "ignore")).items()}
