"""Fixtures and CLI runner that keep generated files inside the repository."""

import os
import shlex
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
POSCAR = "Iron oxide\n1.0\n3 0 0\n0 3 0\n0 0 3\nFe O\n1 1\nDirect\n0 0 0\n0.5 0.5 0.5\n"
TIMING = " General timing and accounting informations for this job:\n Elapsed time (sec): 3600\n"


def put(path, text):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    return path


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.work = ROOT / (".test-" + uuid4().hex)
        self.work.mkdir()
        self.addCleanup(self._remove_workspace)

    def _remove_workspace(self):
        if self.work.resolve().parent != ROOT:
            raise ValueError("Test workspace escaped the repository")
        shutil.rmtree(self.work)

    def calculation(self, name="job", settings="IBRION=-1; NSW=0; KSPACING=0.2\n"):
        directory = self.work / name
        directory.mkdir(parents=True)
        put(directory / "POSCAR", POSCAR)
        put(directory / "INCAR", settings)
        put(directory / "POTCAR", "TITEL = PAW_PBE Fe_pv\nTITEL = PAW_PBE O\n")
        return directory

    def cli(self, *args, env=None, cwd=None, input_text=None, timeout=None):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("SLURM_") and key not in {
                           "FORCE", "FORCE_CONTCAR_RESTART", "VTST_MODE", "SKIP_DIRS", "SKIP_DONE",
                           "ALLOW_LOCAL", "VASP_CMD", "LOBSTER_CMD", "MPI_CMD", "OMP_NUM_THREADS",
                       }}
        environment.update(PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1",
                           PYTHONIOENCODING="utf-8", VASP_BATCH_CONFIG=str(self.work / "config.ini"))
        if env:
            environment.update(env)
        return subprocess.run(
            [sys.executable, "-m", "vasp_batch", *map(str, args)], cwd=str(cwd or self.work),
            env=environment, input=input_text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", check=False, timeout=timeout,
        )

    def mock_command(self, name, contents):
        script = put(self.work / name, contents)
        return " ".join(shlex.quote(str(path)) for path in (sys.executable, script))
