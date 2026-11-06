"""Authority-only operator inbox; no signing key or signing endpoint in this service.

The trusted operator writes an Ed25519 signed envelope atomically to an
independently access-controlled directory. This reader opens it READ-ONLY.
Only the authority container may mount this directory. A new request ID
requires a new independently signed permit.
"""
from __future__ import annotations
import os
import re
import stat
from pathlib import Path
from .core import Denied
from .secure import parse_signed

REQUEST_ID = re.compile(r'[0-9a-f]{32}\Z')
MAX_ENVELOPE = 4096

class OperatorInbox:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        if not self.directory.is_absolute() or self.directory.is_symlink():
            raise Denied('Operator inbox must be an absolute non-symlink directory')
        details = self.directory.stat()
        if not stat.S_ISDIR(details.st_mode) or details.st_mode & 0o022:
            raise Denied('Operator inbox is writable by group/others')

    def get_signed_permit(self, request_id: str) -> bytes:
        if type(request_id) is not str or not REQUEST_ID.fullmatch(request_id):
            raise Denied('Invalid operator request ID')
        directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(request_id + '.json',
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory_fd)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ENVELOPE or info.st_mode & 0o022:
                    raise Denied('Unsafe operator permit file')
                with os.fdopen(fd, 'rb', closefd=False) as stream:
                    body = stream.read(MAX_ENVELOPE + 1)
                if len(body) > MAX_ENVELOPE:
                    raise Denied('Oversized operator permit')
                permit, _ = parse_signed(body)
                if permit.request_id != request_id:
                    raise Denied('Permit does not match request')
                return body
            finally:
                os.close(fd)
        except OSError as exc:
            raise Denied('Operator approval missing') from exc
        finally:
            os.close(directory_fd)
