import ast
import unittest

from support import ROOT, WorkspaceTest, put
from vasp_batch import doctor, slurm


class SlurmTests(WorkspaceTest):
    def test_all_solver_scripts_and_safety_guards(self):
        guards = {
            "vasp-batch": ('exec vasp-batch run "$@"', "SKIP_DIRS"),
            "vasp": ("MKL_NUM_THREADS=1", 'exec "$MPI_CMD" -np "$NPROCS"'),
            "vasp-vtst": ("module command unavailable", "vasp/vtst/6.1.0"),
            "lobster": ("lobster summary", '[[ -n "$config" && -f "$config" ]]'),
            "cp2k": ('if (( status != 0 ))', "result_${jobname}.txt"),
            "gaussian": ("mktemp -d", "EXIT", 'exit "$status"'),
            "gromacs": ("$DEFFNM.tpr", '-deffnm "$DEFFNM"'),
            "lammps": ("set +u", "set -u", 'conda activate "${CONDA_ENV:-ase}"'),
            "raspa": ("share/raspa/forcefield", 'exec "$simulate"'),
        }
        for solver, expected in guards.items():
            with self.subTest(solver=solver):
                output = self.work / (solver + ".sh")
                result = self.cli("script", "generate", solver, "--output", output, "--nodes", "2",
                                  "--ntasks", "12", "--ntasks-per-node", "6", "--cpus-per-task", "3",
                                  "--partition", "myqueue", "--job-name", "my job", "--time", "01:23:00",
                                  "--input", "job's input file", "--stdout", "job space.out")
                self.assertEqual(result.returncode, 0, result.stderr)
                data = output.read_bytes()
                self.assertTrue(data.startswith(b"#!/bin/bash"))
                self.assertTrue(data.endswith(b"\n"))
                self.assertNotIn(b"\r", data)
                text = data.decode("utf-8")
                for marker in ('cd -- "${SLURM_SUBMIT_DIR:-$PWD}"', "#SBATCH --ntasks=12",
                               "#SBATCH --nodes=2", "#SBATCH --ntasks-per-node=6",
                               "#SBATCH --cpus-per-task=3", "#SBATCH --partition=myqueue",
                               '#SBATCH --job-name="my job"', "#SBATCH --time=01:23:00",
                               '#SBATCH --output="job space.out"', *expected):
                    self.assertIn(marker, text)

    def test_dry_submit_and_mock_sbatch(self):
        command = self.mock_command("mock sbatch.py", """import sys
from pathlib import Path
script = Path(sys.argv[1]).read_bytes() if len(sys.argv) > 1 else sys.stdin.buffer.read()
assert script.startswith(b'#!/bin/bash') and b'\\r' not in script
assert b'#SBATCH --ntasks=16' in script
print('Submitted batch job 12345')
""")
        env = {"SBATCH_CMD": command}
        dry = self.cli("script", "submit", "vasp", "--ntasks", "16", "--dry-run", env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertTrue(dry.stdout.startswith("#!/bin/bash\n"))
        self.assertNotIn("Submitted batch job", dry.stdout)
        for output in ([], ["--output", "submit.sh"]):
            result = self.cli("script", "submit", "vasp", "--ntasks", "16", *output, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Submitted batch job 12345", result.stdout)

    def test_runtime_config_and_vtst_selection(self):
        path = put(self.work / "cluster config.ini", "[vasp_vtst]\nmodules = intel custom\n"
                                                    "[slurm]\nntasks = 16\npartition = fast\n")
        result = self.cli("--config", path, "script", "generate", "vasp-batch", "--vtst", "--binary", "vasp_gam")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("VASP_MODULES-'intel custom'", result.stdout)
        self.assertIn("VASP_CMD-vasp_gam", result.stdout)
        self.assertIn("VTST_MODE-1", result.stdout)
        self.assertIn("VASP_BATCH_CONFIG-", result.stdout)
        self.assertIn("#SBATCH --ntasks=16", result.stdout)
        self.assertIn("#SBATCH --partition=fast", result.stdout)

    def test_repository_and_packaged_launchers_match(self):
        for filename, _, _ in slurm.SOLVERS.values():
            self.assertEqual((ROOT / "script" / filename).read_bytes(),
                             (ROOT / "src/vasp_batch/templates/slurm" / filename).read_bytes())


class DoctorTests(WorkspaceTest):
    def test_preparation_tools_are_information_only(self):
        put(self.work / "config.ini", "[tools]\nvaspkit=missing-vaspkit\nnebmake=missing-nebmake\n")
        result = self.cli("doctor", self.work)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        for key in ("vaspkit", "nebmake"):
            self.assertIn("[INFO] [tools] {} unavailable on this host".format(key), result.stdout)

    def test_diagnostics_level_and_content(self):
        directory = self.calculation(settings="ICHARG=11; NCORE=3\n")
        put(directory / "CONTCAR", "broken\n")
        script = directory / "broken.sh"
        script.write_bytes(b"\r\n#!/bin/bash\r\n")
        result = self.cli("doctor", directory, "--ntasks", "28")
        self.assertEqual(result.returncode, 1, result.stderr)
        for observation in ("[ERROR]", "CR/CRLF", "shebang", "KPOINTS", "[WARN]", "CONTCAR",
                            "CHGCAR", "NCORE=3", "[INFO]", "unavailable", "Doctor: "):
            self.assertIn(observation, result.stdout)

    def test_doctor_repository(self):
        result = self.cli("doctor", ROOT)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertIn("Doctor: 0 errors", result.stdout)

    def test_doctor_ignores_dist_contents_even_with_custom_scan_patterns(self):
        distribution = self.calculation("DIST/example")
        (distribution / "broken.sh").write_bytes(b"not a script\r\n")
        (distribution / "POTCAR").unlink()
        self.assertEqual(list(doctor._files(self.work)), [])
        result = self.cli("doctor", self.work, env={"SKIP_DIRS": "other"})
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertNotIn("DIST", result.stdout)
        self.assertIn("Doctor: 0 errors", result.stdout)


class HygieneTests(unittest.TestCase):
    def test_all_required_text_files_are_lf_with_final_newline(self):
        files = [file for file in doctor._files(ROOT)
                 if file.suffix in {".sh", ".py", ".md", ".toml"} or ".ini" in file.suffixes
                 or file.parent.name in {"INCAR", "incar"}]
        for file in files:
            with self.subTest(file=file.relative_to(ROOT)):
                contents = file.read_bytes()
                self.assertNotIn(b"\r", contents)
                self.assertTrue(contents.endswith(b"\n"))
                if file.suffix == ".sh":
                    self.assertTrue(contents.startswith(b"#!/"))

    def test_scientific_templates_match_original_layout(self):
        originals = ROOT / "INCAR"
        packaged = ROOT / "src/vasp_batch/templates/incar"
        self.assertEqual(len(list(originals.iterdir())), 8)
        for file in originals.iterdir():
            self.assertEqual(file.read_bytes(), (packaged / file.name).read_bytes())

    def test_python_38_syntax(self):
        for source in (file for file in doctor._files(ROOT) if file.suffix == ".py"):
            ast.parse(source.read_text(encoding="utf-8"), filename=str(source), feature_version=(3, 8))
