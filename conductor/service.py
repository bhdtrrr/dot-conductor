"""Per-user Windows supervisor. Install this directory outside the monitored checkout."""
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
HOME = Path.home() / ".dot-conductor"
sys.path.insert(0, str(HERE.parent))


def watch():
    import win32job
    from conductor.__main__ import one_instance

    with one_instance(HOME / "service.lock"):
        (HOME / "restart").unlink(missing_ok=True)
        # The kill-on-close job prevents an orphan ngrok listener if Windows
        # terminates the service. A restart also cleans up a crashed worker's tree.
        while not (HOME / "offline").exists():
            logfile = HOME / "online.log"
            if logfile.exists() and logfile.stat().st_size > 2_000_000:
                logfile.replace(HOME / "online.previous.log")
            job = win32job.CreateJobObject(None, "DotConductor-" + uuid4().hex)
            info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
            with logfile.open("a", encoding="utf8") as log:
                with subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), "-I", "-X",
                                       "utf8", "-u", str(Path(__file__).resolve()), "--worker"],
                                      cwd=HOME, creationflags=subprocess.CREATE_NO_WINDOW,
                                      stdout=log, stderr=subprocess.STDOUT) as worker:
                    try:
                        win32job.AssignProcessToJobObject(job, worker._handle)
                        (HOME / "worker.pid").write_text(str(worker.pid))
                        while worker.poll() is None:
                            if (HOME / "offline").exists() or (HOME / "restart").exists():
                                try:
                                    worker.wait(timeout=25)
                                except subprocess.TimeoutExpired:
                                    worker.terminate()
                                break
                            time.sleep(1)
                    finally:
                        job.Close()
            if (HOME / "restart").exists():
                (HOME / "restart").unlink(missing_ok=True)
            elif not (HOME / "offline").exists():
                time.sleep(10)


if __name__ == "__main__":
    if "--worker" in sys.argv:
        import asyncio
        from conductor.online import run
        from conductor.__main__ import one_instance
        with one_instance(HOME / "live.lock"):
            asyncio.run(run())
    else:
        watch()
