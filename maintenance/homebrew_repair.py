"""On-demand repair of the existing SteamOS homebrew directory."""
import os
from pathlib import Path
import stat

from .adoption_blobs import _directory, _file
from .engine import MaintenanceError
from .live_root import _check_host


def _repair_target(parent, uid, gid):
    fd = os.open('homebrew', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        before = {'uid': info.st_uid, 'gid': info.st_gid, 'mode': stat.S_IMODE(info.st_mode)}
        if (info.st_uid, info.st_gid) == (uid, gid):
            if info.st_mode & 0o300 != 0o300:
                raise MaintenanceError('The homebrew directory is not writable and searchable by its owner')
            return {'status': 'healthy', 'before': before, 'after': before.copy()}
        if (info.st_uid, info.st_gid) != (0, 0) or stat.S_IMODE(info.st_mode) != 0o755:
            raise MaintenanceError('The homebrew directory has unexpected ownership or permissions')
        os.fchown(fd, uid, gid)
        os.fsync(fd)
        result = os.fstat(fd)
        after = {'uid': result.st_uid, 'gid': result.st_gid, 'mode': stat.S_IMODE(result.st_mode)}
        if after != {'uid': uid, 'gid': gid, 'mode': 0o755}:
            raise MaintenanceError('Homebrew directory ownership could not be confirmed')
        return {'status': 'repaired', 'before': before, 'after': after}
    finally:
        os.close(fd)


def repair():
    """Repair only the active SteamOS 3.10 deck account's directory."""
    _check_host('/')
    with _file(Path('/etc/passwd')) as (stream, info):
        if info.st_size > 1048576:
            raise MaintenanceError('Account database is too large')
        entries = [line.split(':') for line in stream.read().decode('utf-8').splitlines() if line.startswith('deck:')]
    if len(entries) != 1 or len(entries[0]) != 7 or entries[0][5] != '/home/deck':
        raise MaintenanceError('Expected the deck account at /home/deck')
    try:
        uid, gid = int(entries[0][2]), int(entries[0][3])
    except ValueError as error:
        raise MaintenanceError('Invalid deck account UID or GID') from error
    if not (0 < uid < 2**32 - 1 and 0 < gid < 2**32 - 1):
        raise MaintenanceError('Invalid deck account UID or GID')
    path = Path('/etc/os-release')
    if path.is_symlink():
        path = Path('/usr/lib/os-release')  # _check_host validated the link
    with _file(path) as (stream, info):
        if info.st_size > 65536:
            raise MaintenanceError('OS metadata is too large')
        versions = [line.split('=', 1)[1].strip().strip('"\'') for line in stream.read().decode('utf-8').splitlines() if line.startswith('VERSION_ID=')]
    if len(versions) != 1 or not (versions[0] == '3.10' or versions[0].startswith('3.10.')):
        raise MaintenanceError('This repair is available only for SteamOS 3.10')
    with _directory(Path('/home/deck'), user_from=Path('/home/deck'), user_uid=uid) as parent:
        if os.fstat(parent).st_uid != uid:
            raise MaintenanceError('The deck home directory has an unexpected owner')
        return _repair_target(parent, uid, gid)
