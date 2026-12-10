import csv

from support import POSCAR, WorkspaceTest, put
from vasp_batch import lobster


class LobsterTests(WorkspaceTest):
    def test_init_potcar_and_poscar_elements(self):
        directory = self.calculation()
        result = self.cli("lobster", "init", "job", "--start-energy", "-12",
                          "--basis-function", "Fe 3d 4s", "--pair", "1-2")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (directory / "lobsterin").read_text()
        for value in ("Elements: Fe O", "COHPstartEnergy -12", "basisFunctions Fe 3d 4s",
                      "cohpBetween atom 1 atom 2", "basisSet pbeVaspFit2015"):
            self.assertIn(value, text)
        self.assertNotIn("cohpGenerator", text)
        self.assertNotEqual(self.cli("lobster", "init", "job").returncode, 0)
        (directory / "POTCAR").unlink()
        put(directory / "POSCAR", POSCAR)
        result = self.cli("lobster", "init", "job", "--force", "--smearing-width", "0.25")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (directory / "lobsterin").read_text()
        self.assertIn("gaussianSmearingWidth 0.25", text)
        self.assertIn("cohpGenerator from 0.1 to 3.5 orbitalwise", text)

    def test_mock_run_checks_completion_and_all_spins(self):
        submission = self.work / "submit"
        submission.mkdir()
        directory = self.calculation("submit/job")
        put(directory / "lobsterin", "basisSet pbeVaspFit2015\n")
        put(directory / "WAVECAR", "wavefunctions\n")
        put(directory / "lobsterout", "abs. charge spilling: 98%\n")
        command = self.mock_command("mock lobster.py", """import os
from pathlib import Path
assert os.environ['OMP_NUM_THREADS'] == '3'
Path('lobsterout').write_text('abs. charge spilling: 1.1%\\nabs. charge spilling: 6.0%\\nfinished in\\n')
""")
        env = {"LOBSTER_CMD": command, "SLURM_SUBMIT_DIR": str(submission), "SLURM_CPUS_PER_TASK": "3"}
        result = self.cli("lobster", "run", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("spin 1 abs. charge spilling: 1.1%", result.stdout)
        self.assertIn("WARNING: job spin 2 abs. charge spilling: 6%", result.stdout)
        self.assertTrue(list(directory.glob("lobsterout.before_*")))
        result = self.cli("lobster", "run", env={**env, "LOBSTER_CMD": "unavailable"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SKIP job", result.stdout)
        result = self.cli("lobster", "run", "--skip-done", env={**env, "FORCE": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SKIP job", result.stdout)

    def test_failure_exit_code_for_missing_wavecar_aborted_and_nonzero_process(self):
        directory = self.calculation()
        put(directory / "lobsterin", "basisSet pbeVaspFit2015\n")
        result = self.cli("lobster", "run")
        self.assertEqual(result.returncode, 1)
        self.assertIn("WAVECAR", result.stdout)
        put(directory / "WAVECAR", "wavefunctions\n")
        command = self.mock_command("abort.py", """from pathlib import Path
Path('lobsterout').write_text('abs. charge spilling: 3%\\n')
""")
        result = self.cli("lobster", "run", env={"LOBSTER_CMD": command})
        self.assertEqual(result.returncode, 1)
        self.assertIn("completion footer=False", result.stdout)
        command = self.mock_command("fail.py", """from pathlib import Path
Path('lobsterout').write_text('finished in\\n')
raise SystemExit(7)
""")
        for _ in range(2):
            result = self.cli("lobster", "run", env={"LOBSTER_CMD": command})
            self.assertEqual(result.returncode, 1)
            self.assertIn("LOBSTER exit=7", result.stdout)

    def test_summary_reads_spin_blocks_and_two_column_values(self):
        first = self.calculation("legacy")
        second = self.calculation("modern")
        put(first / "lobsterout", "abs. charge spilling (spin 1): 1.0%\n"
                                 "abs. charge spilling (spin 2): 2.0%\nfinished in 1 s\n")
        put(first / "ICOHPLIST.lobster", "No. atom1 atom2 distance translation ICOHP\n"
                                        "1 Fe1 O2 2.01 0 1 0 -1.5D0\n"
                                        "No. atom1 atom2 distance translation ICOHP\n"
                                        "1 Fe1 O2 2.01 0 1 0 -0.7")
        put(second / "lobsterout", "abs. charge spilling: 2.0%\nfinished in 2 s\n")
        put(second / "ICOHPLIST.lobster", "No. atom1 atom2 distance translation ICOHP\n"
                                         "spin 1 spin 2\n2 O1 Fe2 2.2 0 0 0 -1.7 -0.3\n")
        result = self.cli("lobster", "summary", "--csv", "bonds.csv")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        with (self.work / "bonds.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["Atom1"], "Fe1")
        self.assertEqual(rows[0]["CellY"], "1")
        self.assertEqual(rows[0]["ICOHP_total(eV)"], "-2.2")
        self.assertEqual(rows[0]["ChargeSpilling_down(%)"], "2.0")
        self.assertEqual(rows[1]["ICOHP_down(eV)"], "-0.3")

    def test_legacy_six_columns_and_corrupted_data(self):
        path = put(self.work / "ICOHPLIST.lobster", "No. atom1 atom2 distance ICOHP count\n1 Fe1 O2 2.1 -2.3 4\n")
        bonds = lobster.parse_icohplist(path)
        self.assertEqual(next(iter(bonds)), ("1", "Fe1", "O2", 2.1, "", "", "", 4))
        put(path, "1 Fe1 O2 2.1 garbage 4\n")
        with self.assertRaisesRegex(ValueError, "invalid ICOHP row"):
            lobster.parse_icohplist(path)
