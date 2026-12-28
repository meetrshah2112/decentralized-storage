import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings


NONCE_SIZE = 12


class DecryptionError(Exception):
    pass


def derive_key(secret):
    return hashlib.sha256(secret.encode("utf-8")).digest()


def get_master_key():
    """
    The 256-bit key that protects individual file keys.
    """

    return derive_key(settings.ENCRYPTION_MASTER_KEY)


def generate_file_key():
    """A new random 256-bit key, used for one file only."""

    return AESGCM.generate_key(bit_length=256)


def chunk_position(index, total):
    """
    Authenticated together with each chunk, so that a provider cannot swap,
    repeat or leave out chunks unnoticed.
    """

    return f"shardize-chunk:{index}:{total}".encode()


def encrypt_chunk(file_key, data, index, total):
    """
    Encrypt one chunk using AES-256-GCM.

    Returns:
        encrypted_data
        nonce
    """

    nonce = os.urandom(NONCE_SIZE)

    encrypted_data = AESGCM(file_key).encrypt(
        nonce,
        data,
        chunk_position(index, total),
    )

    return encrypted_data, nonce


def decrypt_chunk(file_key, encrypted_data, nonce, index, total):
    try:
        return AESGCM(file_key).decrypt(
            bytes(nonce),
            encrypted_data,
            chunk_position(index, total),
        )
    except InvalidTag as error:
        raise DecryptionError(
            f"Chunk {index + 1} is damaged or has been modified."
        ) from error


def protect_file_key(file_key):
    """
    Encrypt the per-file AES key using the application's
    master key.

    The master key itself is never stored in the database.
    """

    master_key = get_master_key()

    key_nonce = os.urandom(NONCE_SIZE)

    aes = AESGCM(master_key)

    encrypted_key = aes.encrypt(
        key_nonce,
        file_key,
        None,
    )

    return (
        encrypted_key,
        key_nonce,
    )


def recover_file_key(encrypted_key, key_nonce):
    """
    Recover the original file encryption key.

    Falls back to the legacy secrets so that files stored before a master
    key change stay readable.
    """

    master_keys = [
        get_master_key(),
        *map(derive_key, settings.ENCRYPTION_LEGACY_SECRETS),
    ]

    for master_key in master_keys:
        try:
            return AESGCM(master_key).decrypt(
                bytes(key_nonce),
                bytes(encrypted_key),
                None,
            )
        except InvalidTag:
            continue

    raise DecryptionError(
        "The file key cannot be recovered with the configured master key."
    )


def decrypt_file(
    encrypted_data,
    encrypted_key,
    key_nonce,
    file_nonce,
):
    """
    Decrypt a file stored as one object by versions without chunking.
    """

    file_key = recover_file_key(
        encrypted_key,
        key_nonce,
    )

    aes = AESGCM(file_key)

    try:
        return aes.decrypt(
            bytes(file_nonce),
            encrypted_data,
            None,
        )
    except InvalidTag as error:
        raise DecryptionError(
            "The stored file is damaged or has been modified."
        ) from error
