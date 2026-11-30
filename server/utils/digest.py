import hashlib
from pathlib import Path


def sha256_file(path: Path | str) -> str:
    """Hex SHA-256 of a file, read in chunks"""
    with open(path, 'rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()
