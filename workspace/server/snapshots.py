"""Guard SDK rollback on live projects with other potential editors."""

import hashlib
import os
import tarfile
import tempfile

from saina.harness import LocalSnapshotManager

from .common import contained, require


class ProjectSnapshots(LocalSnapshotManager):
    def __init__(self, *args, readonly, **kwargs):
        super().__init__(*args, **kwargs)
        self.readonly = readonly
        self.current = {}

    def snapshot(self, snap_id, *, strict=True):
        self.current = super().snapshot(snap_id, strict=True)
        return self.current

    def rollback(self, snap_id):
        # Read-only workers already have kernel-enforced read-only mounts.
        # Any unexpected edits must be left alone, including editor saves.
        target = self.manifests[snap_id]
        actual = {rel: hashlib.sha256(path.read_bytes()).hexdigest() for rel, path in self._iter_files()}
        require(actual == self.current, "Project changed after the last snapshot. Rollback stopped.")
        if self.readonly:
            require(target == actual, "Project changed during a read-only check. External changes preserved.")
            return
        changes = {name for name in actual.keys() | target.keys() if actual.get(name) != target.get(name)}
        paths = {name: contained(self.workspace, name) for name in changes}
        with tarfile.open(self.snapshot_path(snap_id), "r:gz") as archive:
            for name, dest in paths.items():
                if name not in target:
                    dest.unlink()
                    continue
                member = archive.getmember(name)
                with archive.extractfile(member) as source:
                    data = source.read()
                require(hashlib.sha256(data).hexdigest() == target[name], "Invalid rollback file.")
                dest.parent.mkdir(parents=True, exist_ok=True)
                # Atomic replacement also avoids writing through a hard link.
                with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
                    tmp.write(data)
                    os.fchmod(tmp.fileno(), member.mode & 0o777)
                os.replace(tmp.name, dest)
        self.current = target
