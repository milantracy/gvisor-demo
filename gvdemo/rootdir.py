"""Folders in shared places, such as /tmp, that root writes in."""

import os
import stat
import sys


def root_only_dir(path):
    """Make the folder path, and stop if a user other than root can change it.

    In /tmp or /var/tmp, another user could make the folder first and put
    symlinks in it, and root would write through them. The parent must be
    root's folder, and sticky or not writable by group or others: then no other user
    can rename or remove root's folder after the check.
    """
    parent = os.lstat(path.parent)
    if parent.st_uid != 0 or not (parent.st_mode & stat.S_ISVTX or
                                  not parent.st_mode & 0o022):
        sys.exit(f"{path.parent} must be a folder (not a symlink) of root "
                 "that is sticky, or that only root can change. "
                 f"The demo does not write in {path}.")
    try:
        path.mkdir(mode=0o755)
    except FileExistsError:  # also a symlink that points nowhere
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        sys.exit(f"{path} must be a folder that only root can change. "
                 f"Remove it, then start again: sudo rm -rf {path}")
