import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings


NONCE_SIZE = 12
KEY_SIZE = 32


class DecryptionError(Exception):
    pass


def derive_key(secret):
    return hashlib.sha256(secret.encode("utf-8")).digest()


def get_master_key():
    """
    The 256-bit key that protects individual file keys.
    """

    return derive_key(settings.ENCRYPTION_MASTER_KEY)


def encrypt_file(file_data):
    """
    Encrypt a file using AES-256-GCM.

    Returns:
        encrypted_data
        file_key
        file_nonce
    """

    # Generate a unique 256-bit key for this file
    file_key = AESGCM.generate_key(bit_length=256)

    # Generate a unique 96-bit nonce
    file_nonce = os.urandom(NONCE_SIZE)

    aes = AESGCM(file_key)

    encrypted_data = aes.encrypt(
        file_nonce,
        file_data,
        None,
    )

    return (
        encrypted_data,
        file_key,
        file_nonce,
    )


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
    Decrypt an encrypted file using AES-256-GCM.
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
