import os
import stat
import subprocess

from oe_patterns_cdk_common.util import Util

SCRIPT = Util.local_path("script_attach_ebs.sh")


def _stub(bin_dir, name, body):
    path = bin_dir / name
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run(tmp_path, mount_rc=0, mountpoint_rc=0, growfs_rc=0, has_fs=True):
    """Run script_attach_ebs.sh (Fn::Sub placeholders filled in) with every
    external command stubbed; each stub logs its arguments to calls.log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    rec = f'echo "$(basename $0) $*" >> {log}'
    _stub(bin_dir, "curl", rec + "\necho token")
    _stub(bin_dir, "aws", rec + "\necho vol-0abc")
    _stub(bin_dir, "lsblk", "echo 'nvme1n1 vol0abc'")
    _stub(bin_dir, "blkid", rec + f"\nexit {0 if has_fs else 2}")
    _stub(bin_dir, "mkfs", rec)
    _stub(bin_dir, "mkdir", rec)
    _stub(bin_dir, "mount", rec + f"\nexit {mount_rc}")
    _stub(bin_dir, "mountpoint", rec + f"\nexit {mountpoint_rc}")
    _stub(bin_dir, "xfs_growfs", rec + f"\nexit {growfs_rc}")
    _stub(bin_dir, "cfn-signal", rec)
    fstab = tmp_path / "fstab"
    script = (
        open(SCRIPT).read()
        .replace("${AWS::StackName}", "teststack")
        .replace("${AWS::Region}", "us-east-1")
        .replace("${AsgId}", "Asg")
        .replace("${EbsId}", "vol-0abc")
        .replace("/etc/fstab", str(fstab))
        + '\necho "REACHED END"\n'
    )
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    calls = log.read_text() if log.exists() else ""
    return r, calls


def test_attach_ebs_mounts_volume(tmp_path):
    r, calls = _run(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "REACHED END" in r.stdout
    assert "mount /dev/nvme1n1 /data" in calls
    assert "cfn-signal" not in calls
    assert "mkfs" not in calls


def test_attach_ebs_formats_volume_without_filesystem(tmp_path):
    r, calls = _run(tmp_path, has_fs=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "mkfs -t xfs /dev/nvme1n1" in calls


def test_attach_ebs_signals_failure_when_mount_fails(tmp_path):
    # without the volume on /data the app would keep its state on the root
    # volume and lose it when the instance is replaced
    r, calls = _run(tmp_path, mount_rc=32)
    assert r.returncode == 1
    assert "REACHED END" not in r.stdout
    assert "cfn-signal --exit-code 1 --stack teststack --resource Asg" in calls


def test_attach_ebs_signals_failure_when_data_is_not_a_mountpoint(tmp_path):
    r, calls = _run(tmp_path, mountpoint_rc=1)
    assert r.returncode == 1
    assert "REACHED END" not in r.stdout
    assert "cfn-signal --exit-code 1" in calls


def test_attach_ebs_growfs_failure_is_not_fatal(tmp_path):
    r, calls = _run(tmp_path, growfs_rc=1)
    assert r.returncode == 0
    assert "REACHED END" in r.stdout
    assert "WARNING: xfs_growfs" in r.stdout
    assert "cfn-signal" not in calls
