import csv
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import POSCAR, ROOT, TIMING, WorkspaceTest, put
from vasp_batch import config, vasp


class GeometryTests(WorkspaceTest):
    def test_valid_vasp5_vasp4_selective_and_three_scale_factors(self):
        path = self.work / "CONTCAR"
        selective = POSCAR.replace("Direct", "Selective dynamics\nCartesian")
        selective = selective.replace("0 0 0\n0.5 0.5 0.5", "0 0 0 T F T\n0.5 0.5 0.5 F F F")
        for text in (POSCAR, POSCAR.replace("Fe O\n", ""), selective,
                     POSCAR.replace("\n1.0\n", "\n1 2 3\n"), POSCAR.replace("\n1.0\n", "\n-3.1D0\n")):
            with self.subTest(text=text):
                self.assertTrue(vasp.validate_contcar(put(path, text)))

    def test_invalid_geometry(self):
        path = self.work / "CONTCAR"
        cases = ("", POSCAR[:-15], POSCAR.replace("1 1", "2 1"),
                 POSCAR.replace("1 1", "1 -1"), POSCAR.replace("1 1", "2"),
                 POSCAR.replace("1.0", "0"), POSCAR.replace("3 0 0", "0 3 0"),
                 POSCAR.replace("Direct", "garbage"), POSCAR.replace("0.5", "NaN"),
                 POSCAR.replace("Direct", "Selective dynamics\nDirect"))
        for text in cases:
            with self.subTest(text=text):
                self.assertFalse(vasp.validate_contcar(put(path, text)))

    def test_protected_static_and_frequency_restart(self):
        for tag in ("NSW=0;IBRION=2", "NSW=9;IBRION=-1", "NSW=1;IBRION=5", "NSW=1;IBRION=8"):
            with self.subTest(tag=tag):
                directory = self.calculation("job" + str(len(list(self.work.iterdir()))), tag)
                put(directory / "CONTCAR", POSCAR.replace("Iron oxide", "Restart"))
                put(directory / "OUTCAR", "previous output\n")
                vasp.prepare_run(directory, "static")
                self.assertEqual((directory / "POSCAR").read_text(), POSCAR)
                self.assertTrue((directory / "OUTCAR.before_static").exists())
                vasp.prepare_run(directory, "force", force_restart=True)
                self.assertEqual((directory / "POSCAR.before_force").read_text(), POSCAR)
                self.assertTrue((directory / "POSCAR").read_text().startswith("Restart"))

    def test_neb_discovery_and_restart(self):
        root = self.work / "NEB"
        root.mkdir()
        put(root / "INCAR", "IMAGES=2; NSW=50; IBRION=3; KSPACING=.25\n")
        put(root / "POTCAR", "test\n")
        for index in range(4):
            image = root / "{:02d}".format(index)
            image.mkdir()
            put(image / "POSCAR", POSCAR)
            put(image / "CONTCAR", POSCAR.replace("Iron oxide", "Updated") if index != 2 else "")
        self.calculation("temp_old")
        self.assertEqual(vasp.discover_calculations([self.work]), [root])
        self.assertEqual(vasp.missing_inputs(root), [])
        warnings = vasp.prepare_run(root, "neb")
        self.assertTrue(any("Ignoring invalid 02" in note for note in warnings))
        for index in (0, 2, 3):
            self.assertEqual((root / "{:02d}".format(index) / "POSCAR").read_text(), POSCAR)
        self.assertTrue((root / "01/POSCAR").read_text().startswith("Updated"))
        self.assertTrue((root / "01/POSCAR.before_neb").exists())
        vasp.prepare_run(root, "endpoints", restart_endpoints=True)
        self.assertTrue((root / "00/POSCAR").read_text().startswith("Updated"))
        (root / "03/POSCAR").unlink()
        self.assertEqual(vasp.missing_inputs(root), ["03/POSCAR"])

    def test_kspacing_alternative_and_empty_kpoints(self):
        directory = self.calculation()
        self.assertEqual(vasp.missing_inputs(directory), [])
        put(directory / "KPOINTS", "")
        self.assertEqual(vasp.missing_inputs(directory), ["KPOINTS"])
        (directory / "KPOINTS").unlink()
        put(directory / "INCAR", "KSPACING=-1\n")
        self.assertEqual(vasp.missing_inputs(directory), ["KPOINTS"])


class ExtractionTests(WorkspaceTest):
    def finished(self, name, contents=POSCAR):
        job = self.calculation(name)
        put(job / "OUTCAR", TIMING)
        if contents is not None:
            put(job / "CONTCAR", contents)
        return job

    def test_extracts_finished_only_and_normalizes_atomically(self):
        job = self.finished("finished")
        original = POSCAR.rstrip().replace("\n", "\r\n").encode()
        (job / "CONTCAR").write_bytes(original)
        incomplete = self.finished("unfinished")
        put(incomplete / "OUTCAR", "interrupted\n")
        unconverged = self.finished("unconverged")
        put(unconverged / "INCAR", "IBRION=2; NSW=2\n")
        self.finished("empty", "")
        self.finished("missing", None)
        self.finished("invalid", POSCAR[:-15])
        neb = self.finished("neb")
        put(neb / "INCAR", "IMAGES=4\n")
        self.finished("unlisted/job")
        for name in ("CONTCARs", "InPuT", "INCAR", "script", "src", "tests", "dist", "tmpstuff", ".hidden"):
            self.finished(name)
        output = self.work / "CONTCARs/finished.vasp"
        put(output, "old\n")
        result = self.cli("extract")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Extracted 1 CONTCAR(s) to CONTCARs. "
                         "Skipped 6 (NEB: 1, not finished: 2, missing or invalid CONTCAR: 3).\n")
        self.assertEqual(output.read_bytes(), POSCAR.encode())
        self.assertEqual((job / "CONTCAR").read_bytes(), original)
        self.assertEqual(list(output.parent.glob("*.vasp")), [output])
        self.assertEqual(list(output.parent.glob(".finished.vasp.*")), [])

    def test_extract_cli_accepts_jobs_and_parent_directories_with_custom_output(self):
        self.finished("parent/selected")
        self.finished("parent/other")
        self.finished("parent/ignored")
        self.finished("unselected")
        self.finished("dist/subdir")
        result = self.cli("extract", "parent", "parent/selected", "dist", "--output", "custom output",
                          env={"SKIP_DIRS": "ignored"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Extracted 2 CONTCAR(s) to custom output. Skipped 0.", result.stdout)
        self.assertEqual({p.name for p in (self.work / "custom output").iterdir()}, {"selected.vasp", "other.vasp"})
        result = self.cli("extract", "parent/selected", "--output", "selected only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p.name for p in (self.work / "selected only").iterdir()], ["selected.vasp"])

    def test_extract_reports_empty_and_errors_for_missing_directory(self):
        result = self.cli("extract")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Extracted 0 CONTCAR(s) to CONTCARs. Skipped 0.\n")
        result = self.cli("extract", "missing")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Directory does not exist: missing", result.stderr)


class OutputTests(WorkspaceTest):
    def test_finished_and_exponent_energy(self):
        out = put(self.work / "OUTCAR", " energy without entropy = -1 energy(sigma->0) = -1.25D+02\n" + TIMING)
        result = vasp.analyze_outcar(out)
        self.assertEqual((result.status, result.energy, result.seconds), (vasp.FINISHED, -125, 3600))

    def test_ionic_limit_and_convergence(self):
        tags = {"NSW": "3", "IBRION": "2", "NELM": "60"}
        out = put(self.work / "OUTCAR", "Iteration 3(8)\n" + TIMING)
        result = vasp.analyze_outcar(out, tags)
        self.assertEqual(result.status, vasp.UNCONVERGED)
        self.assertIn("NSW", result.reason)
        put(out, "Iteration 3(8)\n reached required accuracy - stopping structural energy minimisation\n" + TIMING)
        self.assertEqual(vasp.analyze_outcar(out, tags).status, vasp.FINISHED)

    def test_electronic_limit_and_explicit_convergence_at_limit(self):
        tags = {"IBRION": "-1", "NELM": "4"}
        out = put(self.work / "OUTCAR", " ----- Iteration 1(4) -----\n" + TIMING)
        self.assertEqual(vasp.analyze_outcar(out, tags).status, vasp.UNCONVERGED)
        put(out, " ----- Iteration 1(4) -----\n aborting loop because EDIFF is reached\n" + TIMING)
        self.assertEqual(vasp.analyze_outcar(out, tags).status, vasp.FINISHED)
        put(out, TIMING)
        put(self.work / "OSZICAR", "DAV: 4 -0.5D+01 0.0\n   1 F= -0.5D+01\n")
        self.assertEqual(vasp.analyze_outcar(out, tags).status, vasp.UNCONVERGED)

    def test_earlier_electronic_failure_and_incomplete_run(self):
        out = put(self.work / "OUTCAR", "NELM = 2; NELMIN=1\nIteration 1(2)\nIteration 2(1)\n" + TIMING)
        self.assertEqual(vasp.analyze_outcar(out).status, vasp.UNCONVERGED)
        put(out, "Iteration 1(4)\n")
        self.assertEqual(vasp.analyze_outcar(out).status, vasp.FAILED)
        put(out, "Internal error in subroutine\n" + TIMING)
        self.assertEqual(vasp.analyze_outcar(out).status, vasp.FAILED)

    def test_ibzkpt_warning_does_not_fail_converged_job(self):
        put(self.work / "INCAR", "NSW=50; IBRION=2\n")
        put(self.work / "OUTCAR", "reached required accuracy\nenergy(sigma->0) = -10.0\n" + TIMING)
        vasp_out = self.work / "vasp.out"
        put(
            vasp_out,
            " VERY BAD NEWS! internal error in subroutine IBZKPT:\n"
            " Reciprocal lattice and k-lattice belong to different class of lattices. "
            "Often results are still useful...      96\n"
            "[vasp-batch] exit code: 0\n",
        )
        self.assertEqual(vasp.analyze_calculation(self.work).status, vasp.FINISHED)

        put(
            vasp_out,
            " VERY BAD NEWS! internal error in subroutine IBZKPT:\n"
            "[vasp-batch] exit code: 1\n",
        )
        self.assertEqual(vasp.analyze_calculation(self.work).status, vasp.FAILED)

        put(vasp_out, "Internal error in subroutine SGRCON:\n[vasp-batch] exit code: 0\n")
        self.assertEqual(vasp.analyze_calculation(self.work).status, vasp.FAILED)

    def test_neb_requires_every_image_and_reports_highest_energy(self):
        directory = self.work
        put(directory / "INCAR", "IMAGES=2; NSW=100; NELM=4; IBRION=3\n")
        for index in (1, 2):
            (directory / "{:02d}".format(index)).mkdir()
        put(directory / "01/OUTCAR", "reached required accuracy\nenergy(sigma->0) = -1.0\n" + TIMING)
        self.assertEqual(vasp.analyze_calculation(directory).status, vasp.FAILED)
        out = put(directory / "02/OUTCAR", "energy(sigma->0) = -2.0\nIteration 1(4)\n" + TIMING)
        self.assertEqual(vasp.analyze_calculation(directory).status, vasp.UNCONVERGED)
        put(out, "energy(sigma->0) = -2.0\n" + TIMING)
        analysis = vasp.analyze_calculation(directory)
        self.assertEqual((analysis.status, analysis.energy), (vasp.FINISHED, -1.0))


class EnvironmentTests(unittest.TestCase):
    def test_intel_setup_shell_and_environment_snapshot(self):
        overrides = {"INTEL_SETVARS": "mock setvars.sh", "VASP_MODULES": ""}
        snapshot = subprocess.CompletedProcess(
            [], 0, b"\0FOO_ONEAPI=bar\0VASP_BIN_DIR=\0PATH=/oneapi/bin\0",
        )
        with patch.dict(os.environ, overrides), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(shutil, "which", return_value="mock-bash"), \
                patch.object(subprocess, "run", return_value=snapshot) as run:
            env = vasp.vasp_environment(config.DEFAULTS, vtst=False, local=False)

        (command,), kwargs = run.call_args
        self.assertEqual(command[:2], ["mock-bash", "-lc"])
        self.assertEqual(kwargs["env"]["INTEL_SETVARS"], overrides["INTEL_SETVARS"])
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertTrue(kwargs["check"])
        self.assertNotIn("stderr", kwargs)
        self.assertIn(
            'if ! source "$INTEL_SETVARS" >"$intel_log" 2>&1; then\n'
            '        cat -- "$intel_log" >&2\n'
            '        rm -f -- "$intel_log"\n'
            '        exit 2\n'
            '    fi\n'
            '    rm -f -- "$intel_log"\n',
            command[2],
        )
        self.assertLess(command[2].index('source "$INTEL_SETVARS"'), command[2].index("env -0"))
        self.assertEqual(env["FOO_ONEAPI"], "bar")
        self.assertEqual(env["PATH"], "/oneapi/bin")

    def test_intel_setup_with_bash(self):
        bash = shutil.which("bash")
        if not bash or subprocess.run(
            [bash, "-c", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode != 0:
            self.skipTest("Executable Bash is required")

        real_run = subprocess.run
        completed = []

        def capture_stderr(*args, **kwargs):
            result = real_run(*args, stderr=subprocess.PIPE, **kwargs)
            completed.append(result)
            return result

        banner = ":: initializing oneAPI environment ..."
        error = "mock oneAPI setup failed"
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            setvars = Path(directory) / "mock setvars.sh"
            put(setvars, "echo '{}'\necho 'setup stderr' >&2\nexport FOO_ONEAPI=bar\n".format(banner))
            with patch.dict(os.environ, {"INTEL_SETVARS": setvars.as_posix(), "VASP_MODULES": ""}), \
                    patch.object(subprocess, "run", side_effect=capture_stderr):
                env = vasp.vasp_environment(config.DEFAULTS, vtst=False, local=False)
                self.assertEqual(env["FOO_ONEAPI"], "bar")
                self.assertNotIn(banner.encode(), completed[0].stdout)
                self.assertEqual(completed[0].stderr, b"")

                put(setvars, "echo '{}'\necho '{}' >&2\nreturn 17\n".format(banner, error))
                with self.assertRaises(subprocess.CalledProcessError) as failed:
                    vasp.vasp_environment(config.DEFAULTS, vtst=False, local=False)
                self.assertEqual(failed.exception.returncode, 2)
                self.assertIn(error.encode(), failed.exception.stderr)
                self.assertIn(banner.encode(), failed.exception.stderr)
                self.assertNotIn(banner.encode(), failed.exception.stdout)


class BatchTests(WorkspaceTest):
    def rows(self, name="result.csv"):
        with (self.work / name).open(newline="", encoding="utf-8") as stream:
            return list(csv.DictReader(stream))

    def test_mock_vasp_workflow_and_result_backups(self):
        self.calculation("converged, quoted")
        self.calculation("max iterations", "IBRION=2; NSW=1; NELM=4; KSPACING=0.2\n")
        self.calculation("z-incomplete", "IBRION=2; NSW=5\n")
        command = self.mock_command("mock vasp.py", """import os
from pathlib import Path
assert os.environ['OMP_NUM_THREADS'] == os.environ['MKL_NUM_THREADS'] == '1'
Path('OUTCAR').write_text('Iteration 1(2)\\nenergy(sigma->0) = -2.5d1\\nGeneral timing\\n')
""")
        env = {"VASP_CMD": command, "INTEL_SETVARS": "", "VASP_BIN_DIR": "", "MPI_CMD": "direct"}
        run = self.cli("run", "--local", env=env)
        self.assertEqual(run.returncode, 1, (run.stdout, run.stderr))
        self.assertEqual([row["Status"] for row in self.rows()], ["FINISHED", "UNCONVERGED", "FAILED"])
        self.assertEqual(self.rows()[0]["Energy(eV)"], "-25")
        self.assertNotEqual(self.rows()[0]["CompletedAt"], "NA")
        report = self.cli("status", "--csv", "status.csv")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("INCOMPLETE", report.stdout)
        self.assertEqual([row["Status"] for row in self.rows("status.csv")],
                         ["FINISHED", "UNCONVERGED", "INCOMPLETE"])
        run = self.cli("run", "--local", "--fail-fast", env=env)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("SKIP converged, quoted", run.stdout)
        self.assertTrue(list(self.work.glob("result.csv.before_*")))
        self.assertTrue(list((self.work / "max iterations").glob("OUTCAR.before_*")))
        self.assertEqual(len(self.rows()), 2)

    def test_result_is_updated_before_the_next_vasp_launch(self):
        self.calculation("first")
        self.calculation("second")
        put(self.work / "result.csv", "previous run\n")
        command = self.mock_command("mock vasp.py", """import csv
from pathlib import Path

root = Path.cwd().parent
if Path.cwd().name == 'first':
    backups = list(root.glob('result.csv.before_*'))
    assert len(backups) == 1 and backups[0].read_text() == 'previous run\\n'
else:
    with (root / 'result.csv').open(newline='', encoding='utf-8') as stream:
        rows = list(csv.DictReader(stream))
    assert [(row['Folder'], row['Status']) for row in rows] == [('first', 'FINISHED')]
Path('OUTCAR').write_text('energy(sigma->0) = -1.0\\nGeneral timing\\n')
""")
        run = self.cli("run", "--local", env={
            "VASP_CMD": command, "INTEL_SETVARS": "", "VASP_BIN_DIR": "",
            "VASP_MODULES": "", "MPI_CMD": "direct",
        })
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        self.assertEqual([(row["Folder"], row["Status"]) for row in self.rows()],
                         [("first", "FINISHED"), ("second", "FINISHED")])
        self.assertEqual(len(list(self.work.glob("result.csv.before_*"))), 1)

    def test_dry_run_needs_no_slurm_and_writes_nothing(self):
        self.calculation()
        before = list(self.work.rglob("*"))
        run = self.cli("run", "--dry-run")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("WOULD_RUN", run.stdout)
        self.assertEqual(list(self.work.rglob("*")), before)
        run = self.cli("run")
        self.assertEqual(run.returncode, 2)
        self.assertIn("ALLOW_LOCAL=1", run.stderr)

    def test_slurm_working_directory_and_nonzero_exit_with_footer(self):
        submission = self.work / "submission"
        submission.mkdir()
        directory = self.calculation("submission/job")
        command = self.mock_command("fail vasp.py", """from pathlib import Path
Path('OUTCAR').write_text('General timing\\n')
raise SystemExit(17)
""")
        run = self.cli("run", env={
            "VASP_CMD": command, "INTEL_SETVARS": "", "VASP_BIN_DIR": "", "MPI_CMD": "direct",
            "SLURM_JOB_ID": "123", "SLURM_NTASKS": "1", "SLURM_SUBMIT_DIR": str(submission),
        })
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertTrue((submission / "result.csv").exists())
        self.assertEqual(vasp.analyze_calculation(directory).status, vasp.FAILED)
        self.assertFalse((directory / "vasp_completed_at.txt").exists())

    def test_invalid_allocations_are_rejected(self):
        self.calculation()
        for env in ({"SLURM_NTASKS": "0"}, {"SLURM_NPROCS": "2 nodes"}, {"SLURM_NTASKS": "-8"}):
            with self.subTest(env=env):
                self.assertEqual(self.cli("run", "--dry-run", env=env).returncode, 2)
        with patch.dict(os.environ, {"SLURM_NTASKS": "3", "SLURM_NPROCS": "3"}):
            with self.assertRaisesRegex(ValueError, "allocated Slurm tasks"):
                vasp.effective_tasks(4, config.load_config(self.work / "none.ini"))
