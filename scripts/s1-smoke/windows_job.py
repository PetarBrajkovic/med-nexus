import os
import subprocess
from contextlib import closing
from time import monotonic, sleep

import psutil
import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32job
import win32process


def listeners(ports):
    return [
        conn for conn in psutil.net_connections(kind="tcp")
        if conn.status == psutil.CONN_LISTEN and conn.laddr.port in ports
    ]


class OwnedProcess:
    def __init__(self):
        self.job = win32job.CreateJobObject(None, "")
        self.root = None
        self.root_pid = None
        self.assigned = False

    def start(self, argv, cwd, env):
        limit = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        limit["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limit)
        security = pywintypes.SECURITY_ATTRIBUTES()
        security.bInheritHandle = True
        with closing(win32file.CreateFile(
            "NUL", win32con.GENERIC_READ | win32con.GENERIC_WRITE,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE, security,
            win32con.OPEN_EXISTING, 0, None,
        )) as nul:
            startup = win32process.STARTUPINFO()
            startup.dwFlags = win32process.STARTF_USESTDHANDLES
            startup.hStdInput = startup.hStdOutput = startup.hStdError = nul
            command = subprocess.list2cmdline([os.fspath(arg) for arg in argv])
            flags = win32process.CREATE_SUSPENDED | win32process.CREATE_NO_WINDOW
            self.root, thread, self.root_pid, _ = win32process.CreateProcess(
                None, command, None, None, True, flags, env, str(cwd), startup,
            )
            with closing(thread):
                win32job.AssignProcessToJobObject(self.job, self.root)
                self.assigned = True
                win32process.ResumeThread(thread)

    def wait(self, seconds):
        if win32event.WaitForSingleObject(self.root, int(seconds * 1000)) == win32event.WAIT_TIMEOUT:
            raise TimeoutError
        return win32process.GetExitCodeProcess(self.root)

    def poll(self):
        try:
            return self.wait(0)
        except TimeoutError:
            return None

    def owns(self, pid):
        if not pid:
            return False
        try:
            with closing(win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)) as handle:
                return win32job.IsProcessInJob(handle, self.job)
        except pywintypes.error:
            return False

    def active(self):
        return win32job.QueryInformationJobObject(
            self.job, win32job.JobObjectBasicAccountingInformation,
        )["ActiveProcesses"]

    def stop(self):
        if self.root is not None and not self.assigned and self.poll() is None:
            win32process.TerminateProcess(self.root, 1)
        if self.active():
            win32job.TerminateJobObject(self.job, 1)
        if self.root is not None:
            self.wait(15)
        deadline = monotonic() + 15
        while self.active():
            if monotonic() >= deadline:
                raise TimeoutError
            sleep(0.05)

    def close(self):
        self.stop()
        if self.root is not None:
            self.root.Close()
        self.job.Close()
