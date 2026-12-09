"""Fixed systemd bootstrap for the browser-only SPACE guest.

The unit must use KillMode=control-group and a dedicated cgroup. On restart,
prove that this bootstrap and its ancestors are the only remaining members
before reconciling old browser launch records. No general command interface.
"""
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess

ROOT = Path('/opt/radhouse-browser-root')
CGROUP = '/system.slice/radhouse-space-browser.service'
UID = 1000
STALE_CHROMIUM_LOCKS = ('SingletonLock', 'SingletonSocket', 'SingletonCookie', 'DevToolsActivePort')
PIVOT_ROOT_SYSCALL = {'x86_64': 155, 'aarch64': 41}


def verify_empty_service(proc=Path('/proc'), cgroups=Path('/sys/fs/cgroup')):
    own = (proc / 'self/cgroup').read_text().splitlines()
    if own != ['0::' + CGROUP]:
        raise RuntimeError('dedicated_browser_cgroup_required')
    ancestors, current = set(), os.getpid()
    for _ in range(32):
        if current <= 1:
            break
        ancestors.add(current)
        status = dict(line.split(':', 1) for line in (proc / str(current) / 'status').read_text().splitlines() if ':' in line)
        current = int(status['PPid'])
    else:
        raise RuntimeError('browser_ancestry_unconfirmed')
    group = cgroups / CGROUP.lstrip('/')
    if any(path.is_dir() for path in group.iterdir()):
        raise RuntimeError('browser_child_cgroup_unconfirmed')
    members = {int(value) for value in (group / 'cgroup.procs').read_text().split()}
    if os.getpid() not in members or not members <= ancestors:
        raise RuntimeError('previous_browser_processes_remain')


def clean_retained_profiles(state):
    """Retain chrome-profile dirs after process death; unlink stale Chromium locks only."""
    profiles_dir = state / 'profiles'
    cleaned = 0
    if not (profiles_dir.exists() or profiles_dir.is_symlink()):
        return cleaned
    info = profiles_dir.lstat()
    if profiles_dir.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != UID or info.st_mode & 0o077:
        raise RuntimeError('private_browser_profile_required')
    for entry in sorted(profiles_dir.iterdir()):
        if re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', entry.name) is None:
            raise RuntimeError('browser_profile_identity_unconfirmed')
        entry_info = entry.lstat()
        if entry.is_symlink() or not stat.S_ISDIR(entry_info.st_mode) or entry_info.st_uid != UID or entry_info.st_mode & 0o077:
            raise RuntimeError('private_browser_profile_required')
        chrome_profile = entry / 'chrome-profile'
        if not (chrome_profile.exists() or chrome_profile.is_symlink()):
            continue
        profile_info = chrome_profile.lstat()
        if (chrome_profile.is_symlink() or not stat.S_ISDIR(profile_info.st_mode)
                or profile_info.st_uid != UID or profile_info.st_mode & 0o077):
            raise RuntimeError('private_browser_profile_required')
        for name in STALE_CHROMIUM_LOCKS:
            artifact = chrome_profile / name
            if artifact.exists() or artifact.is_symlink():
                # Never follow symlinks; unlink the exact lock entry only.
                artifact.unlink(missing_ok=True)
                cleaned += 1
    return cleaned


def reconcile(state):
    database = state / 'launches.sqlite3'
    retired_launches = 0
    if database.exists():
        info = database.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != UID or info.st_mode & 0o077:
            raise RuntimeError('private_browser_database_required')
        with sqlite3.connect(database) as connection:
            rows = connection.execute('SELECT id, state FROM launches').fetchall()
            for identity, _ in rows:
                if re.fullmatch(r'[a-f0-9]{32}', identity) is None:
                    raise RuntimeError('browser_identity_unconfirmed')
                directory = state / identity
                if directory.exists() or directory.is_symlink():
                    info = directory.lstat()
                    if not stat.S_ISDIR(info.st_mode) or info.st_uid != UID:
                        raise RuntimeError('private_browser_generation_required')
                    shutil.rmtree(directory)
            connection.execute("UPDATE launches SET state='retired' WHERE state NOT IN ('retired', 'failed')")
            has_leases = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='profile_leases'"
            ).fetchone()
            if has_leases is not None:
                connection.execute("UPDATE profile_leases SET state='idle', launch_id=NULL WHERE state!='idle'")
            retired_launches = sum(value not in {'retired', 'failed'} for _, value in rows)
    cleaned_locks = clean_retained_profiles(state)
    # Counts only: no URLs, credentials, input or profile content in the journal.
    if database.exists() or cleaned_locks:
        print(json.dumps({'browser_startup_reconciled': True,
                          'retired_launches': retired_launches,
                          'cleaned_profile_locks': cleaned_locks}), flush=True)


def main():
    machine = os.uname().machine
    if os.geteuid() != 0 or machine not in PIVOT_ROOT_SYSCALL:
        raise RuntimeError('guest_bootstrap_platform_required')
    os.umask(0o077)
    verify_empty_service()
    state_rel = os.environ.get('RADHOUSE_BROWSER_STATE', '/state/browser').lstrip('/')
    reconcile(ROOT / state_rel)
    subprocess.run(['mount', '--make-rprivate', '/'], check=True)
    subprocess.run(['mount', '--bind', str(ROOT), str(ROOT)], check=True)
    for name in ('proc', 'dev', 'sys'):
        (ROOT / name).mkdir(exist_ok=True)
    subprocess.run(['mount', '-t', 'proc', 'proc', str(ROOT / 'proc')], check=True)
    subprocess.run(['mount', '--rbind', '/dev', str(ROOT / 'dev')], check=True)
    subprocess.run(['mount', '--make-rslave', str(ROOT / 'dev')], check=True)
    subprocess.run(['mount', '-t', 'sysfs', '-o', 'ro', 'sysfs', str(ROOT / 'sys')], check=True)
    os.chdir(ROOT)
    Path('.oldroot').mkdir(exist_ok=True)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(PIVOT_ROOT_SYSCALL[machine], ctypes.c_char_p(b'.'), ctypes.c_char_p(b'.oldroot')) != 0:
        raise OSError(ctypes.get_errno(), 'browser_pivot_failed')
    os.chdir('/')
    if libc.umount2(ctypes.c_char_p(b'/.oldroot'), 2) != 0:
        raise OSError(ctypes.get_errno(), 'browser_oldroot_detach_failed')
    os.rmdir('/.oldroot')
    os.setgroups([]); os.setgid(UID); os.setuid(UID)
    os.chdir('/opt/candidate')
    os.execv('/usr/local/bin/python', ['python', '-P', 'runtime/selkies/space_guest.py',
        '--state', os.environ.get('RADHOUSE_BROWSER_STATE', '/state/browser'),
        '--proxy', os.environ['RADHOUSE_PUBLIC_PROXY'],
        '--credential-file', os.environ.get('RADHOUSE_BROWSER_CREDENTIAL_FILE', '/state/browser-credential')])


if __name__ == '__main__':
    main()
