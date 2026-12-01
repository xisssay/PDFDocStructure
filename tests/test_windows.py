import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from gui import Viewer


@unittest.skipUnless(os.name == 'nt', 'Windows process tree')
class WindowsTest(unittest.TestCase):
    def test_close_releases_file_opened_by_grandchild(self):
        with TemporaryDirectory() as folder:
            lock = Path(folder) / 'занятый файл'
            child = "import sys,time; f=open(sys.argv[1],'wb'); time.sleep(60)"
            worker = "import sys,subprocess; subprocess.run([sys.executable,'-c',*sys.argv[1:]])"
            viewer = Viewer.__new__(Viewer)
            viewer.process = subprocess.Popen([sys.executable, '-c', worker, child, str(lock)])
            viewer.doc = viewer.temp = None
            viewer.root = Mock()
            try:
                for _ in range(100):
                    if lock.exists():
                        break
                    time.sleep(.05)
                self.assertTrue(lock.exists())
            finally:
                viewer.close()
            lock.unlink()
            viewer.root.destroy.assert_called_once()
