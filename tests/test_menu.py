import configparser
import csv
import io
import shlex
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from support import POSCAR, TIMING, WorkspaceTest, put
from test_prep import FIXED, FIX_MODES_132
from vasp_batch import incar, menu


class MenuTests(WorkspaceTest):
    def menu_cli(self, *lines, args=(), env=None):
        return self.cli(*args, input_text="".join(line + "\n" for line in lines), timeout=60, env=env)

    def task(self, code, *lines, local_config=False):
        env = {"VASP_BATCH_CONFIG": ""} if local_config else None
        result = self.menu_cli(*lines, args=("-t", code), env=env)
        self.assert_success(result)
        return result.stdout

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")

    def assert_lf(self, path):
        data = path.read_bytes()
        self.assertNotIn(b"\r", data)
        self.assertTrue(data.endswith(b"\n"), path)
        return data.decode("utf-8")

    def assert_no_fix_artifacts(self, directory):
        for name in ("POSCAR.unfixed", "POSCAR_FIX", "POSCAR_FIX.vasp"):
            self.assertFalse((directory / name).exists(), directory / name)
        self.assertEqual(list(directory.glob(".vaspkit-*")), [])

    def assert_neb_movie(self, directory, image_count):
        headers = [line for line in self.assert_lf(directory / "movie.xyz").splitlines()
                   if line.startswith('Lattice="')]
        self.assertEqual([line.rsplit("image=", 1)[-1] for line in headers],
                         ["{:02d}".format(index) for index in range(image_count + 2)])

    def script_arguments(self, relative_path):
        script = self.assert_lf(self.work / relative_path)
        self.assertTrue(script.startswith("#!/bin/bash"))
        line, = (line for line in script.splitlines() if line.startswith("    set -- "))
        return shlex.split(line)[2:]

    def input_file(self, relative_path, text=POSCAR):
        path = self.work / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        return put(path, text)

    def csv_rows(self, filename):
        return list(csv.DictReader(self.assert_lf(self.work / filename).splitlines()))

    def assert_prompts(self, output, count):
        self.assertEqual(output.count(menu.PROMPT), count, output)

    def test_main_menu_has_exactly_three_sections_and_exits_cleanly(self):
        for lines in (("0",), ("q",), ("3", "QUIT"), ("exit",), (), ("",), ("11",)):
            with self.subTest(lines=lines):
                result = self.menu_cli(*lines)
                self.assert_success(result)
                self.assertTrue(result.stdout.startswith(
                    "========== VASP-BATCH v1.0.0 ==========\n"
                    "当前目录: {}\n\n"
                    "  1) 生成 VASP 任务文件（单任务 / 多任务 Input 批量）\n"
                    "  2) 生成 LOBSTER 任务文件（单任务 / 多任务批量）\n"
                    "  3) 结果汇总与结构提取（VASP 汇总 / ICOHP 汇总 / 提取 CONTCAR）\n"
                    "  0) 退出\n"
                    "提示: 输入 1-3 进入子菜单，或直接输入功能码（如 11 / 12 / 31 / 33），q 退出\n"
                    .format(self.work) + menu.PROMPT
                ))

    def test_invalid_choices_reprompt_and_zero_returns_to_main(self):
        result = self.menu_cli("wrong", "5", "3", "41", "0", "0", args=("menu",))
        self.assert_success(result)
        self.assertEqual(result.stdout.count("无效选择"), 3)
        self.assert_prompts(result.stdout, 6)
        self.assertEqual(result.stdout.count("========== VASP-BATCH"), 2)
        for code, name in (("31", "VASP 结果汇总"), ("32", "LOBSTER / ICOHP"), ("33", "提取已完成任务")):
            self.assertIn("{}) {}".format(code, name), result.stdout)
        self.assertIn("0) 返回主菜单", result.stdout)

    def test_direct_codes_work_from_main_and_every_submenu(self):
        for section in ("", "1", "2", "3"):
            with self.subTest(section=section):
                lines = ([section] if section else []) + ["31"]
                result = self.menu_cli(*lines)
                self.assert_success(result)
                self.assertIn("Energy(eV)", result.stdout)
                self.assert_prompts(result.stdout, len(lines))
        self.assertEqual(self.csv_rows("result.csv"), [])

    def test_single_shot_flags_help_and_unknown_code(self):
        for flag in ("-t", "--task"):
            result = self.menu_cli(args=(flag, "31"))
            self.assert_success(result)
            self.assert_prompts(result.stdout, 0)
            self.assertNotIn("========== VASP-BATCH", result.stdout)
        result = self.menu_cli(args=("--task", "51"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("ERROR: 未知功能码 '51'", result.stderr)
        self.assertIn("(e.g. 11, 12, 31, 33)", " ".join(self.menu_cli(args=("--help",)).stdout.split()))

    def test_task_errors_exit_menu_and_single_shot_with_failure(self):
        for error_type in (OSError, ValueError, configparser.Error, subprocess.SubprocessError):
            with self.subTest(error_type=error_type):
                with patch("vasp_batch.vasp.status_report", side_effect=error_type("task failed")):
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                        with patch("builtins.input", side_effect=["3", "31"]) as prompt:
                            self.assertEqual(menu.run_menu(self.work / "config.ini"), 2)
                            self.assertEqual(prompt.call_count, 2)
                        with patch("builtins.input") as prompt:
                            self.assertEqual(menu.run_task("31", self.work / "config.ini"), 2)
                            prompt.assert_not_called()
                self.assertEqual(errors.getvalue(), "ERROR: task failed\n" * 2)

    def test_keyboard_interrupt_and_quit_during_task(self):
        path = self.work / "config.ini"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            with patch("builtins.input", side_effect=["11", KeyboardInterrupt]) as prompt:
                self.assertEqual(menu.run_menu(path), 130)
                self.assertEqual(prompt.call_count, 2)
            with patch("builtins.input", side_effect=KeyboardInterrupt):
                self.assertEqual(menu.run_task("11", path), 130)
        self.assertEqual(errors.getvalue(), "\n已中断\n" * 2)
        result = self.menu_cli("21", "exit")
        self.assert_success(result)
        self.assert_prompts(result.stdout, 2)
        self.assertFalse((self.work / "lobsterin").exists())

    def test_overwrite_prompt_lists_first_five_sorted_unique_names(self):
        paths = [Path("job") / name for name in ("F", "A", "B", "E", "C", "D", "F")]
        with patch("builtins.input", return_value="") as prompt:
            self.assertFalse(menu._confirm_overwrite(paths))
        prompt.assert_called_once_with(
            "发现 6 个已有文件（job/A、job/B、job/C、job/D、job/E 等），是否覆盖？ [y/N] " + menu.PROMPT
        )

    def preparation_config(self, contents=""):
        command = self.mock_command("mock vaspkit.py", r"""import sys
from pathlib import Path

task, *prompts = sys.stdin.read().splitlines()
poscar = Path('POSCAR')
if task == '105':
    assert Path.cwd().name.startswith('.vaspkit-')
    assert prompts == ['structure.cif', '']
    assert Path(prompts[0]).read_bytes() == b'opaque CIF\n'
    poscar.write_bytes({poscar!r})
    Path('side-output').touch()
elif task == '102':
    assert prompts == ['2', '0'] and poscar.is_file()
    Path('KPOINTS').write_bytes(b'mock mesh\n0\nGamma\n1 1 1\n0 0 0\n')
elif task == '103':
    assert not prompts and poscar.is_file()
    Path('POTCAR').write_bytes(b'Fe potential\nO potential\n')
elif task == '402':
    assert Path.cwd().name.startswith('.vaspkit-')
    if prompts == ['1', '0']:
        print({fix_menu!r})
        raise SystemExit(0)
    assert prompts == ['1', '1', '0.5', '2', '1-3']
    assert b'Selective dynamics' not in poscar.read_bytes()
    Path('POSCAR_FIX').write_bytes({fixed!r})
elif task == '505':
    assert len(prompts) == 1 and '"' not in prompts[0]
    ini, fin, images = prompts[0].split()
    for arg in (ini, fin):
        path = Path(arg)
        assert not path.anchor and '..' not in path.parts and '\\' not in arg
        assert path.suffix.lower() != '.cif'
    if Path('INI.CIF').is_file():
        scratch, filename = ini.split('/')
        assert scratch.startswith('.vaspkit-') and filename == 'ini.vasp'
        assert Path(ini).is_file()
    elif Path('ini.vasp').is_file() and Path('fin.vasp').is_file():
        assert (ini, fin) == ('ini.vasp', 'fin.vasp')
    start = Path(ini).read_bytes()
    finish = Path(fin).read_bytes()
    for index in range(int(images) + 2):
        folder = Path('{{:02d}}'.format(index))
        folder.mkdir(exist_ok=True)
        (folder / 'POSCAR').write_bytes(finish if index == int(images) + 1 else start)
else:
    raise ValueError(task)
""".format(poscar=POSCAR.encode(), fixed=FIXED.encode(), fix_menu=FIX_MODES_132))
        return self.input_file("vasp-batch.ini", """[tools]
vaspkit = {}
[kpoints]
gamma_only = yes
[neb]
spring = -3
lclimb = no
[vasp_gen]
incar_overrides = ENCUT=540
{}""".format(command, contents))

    def test_single_vasp_defaults_and_processes_vasp_without_extra_prompts(self):
        vasp_source = self.input_file("sample.VASP")
        original = POSCAR.rstrip().replace("\n", "\r\n").encode()
        vasp_source.write_bytes(original)
        self.preparation_config()
        output = self.task("11", "", local_config=True)
        self.assert_prompts(output, 1)
        self.assertIn("计算类型 [默认 1]", output)
        self.assertIn("下一步: sbatch vasp6.1.0.sh", output)
        self.assertIn("提示: 自旋设置: 含磁性元素（Fe），已设 ISPIN=2, MAGMOM=1*4 1*0", output)
        tags = incar.load(self.work / "INCAR")
        self.assertEqual([tags[key] for key in ("IBRION", "ISIF", "NCORE", "ENCUT")], ["2", "2", "14", "540"])
        self.assertEqual((tags["ISPIN"], tags["MAGMOM"]), ("2", "1*4 1*0"))
        self.assertEqual(vasp_source.read_bytes(), original)
        self.assertEqual(self.assert_lf(self.work / "POSCAR"), FIXED)
        self.assert_no_fix_artifacts(self.work)
        self.assertIn("Gamma\n1 1 1\n", self.assert_lf(self.work / "KPOINTS"))
        self.assertEqual(self.assert_lf(self.work / "POTCAR"), "Fe potential\nO potential\n")
        self.assertIn("#SBATCH --ntasks=28\n", self.assert_lf(self.work / "vasp6.1.0.sh"))

    def test_vasp_reuses_existing_kpoints_and_potcar_without_overwrite_prompt(self):
        self.preparation_config()
        self.input_file("POSCAR", FIXED)
        self.input_file("Input/job.vasp", FIXED)
        for code, directory in (("11", Path(".")), ("12", Path("job"))):
            with self.subTest(code=code):
                mesh = self.input_file(directory / "KPOINTS", "existing mesh\n")
                potentials = self.input_file(directory / "POTCAR", "existing potentials\n")
                incar_path = self.work / directory / "INCAR"
                self.assertFalse(incar_path.exists())

                output = self.task(code, "", local_config=True)

                self.assert_prompts(output, 1)
                self.assertNotIn("[y/N]", output)
                self.assertEqual(incar.load(incar_path)["ISIF"], "2")
                self.assertEqual(mesh.read_bytes(), b"existing mesh\n")
                self.assertEqual(potentials.read_bytes(), b"existing potentials\n")

    def test_single_vasp_rerun_confirms_incar_and_script_and_reuses_kpoints_and_potcar(self):
        self.preparation_config()
        poscar = self.input_file("POSCAR", FIXED)
        self.task("11", "", local_config=True)
        incar_path = self.work / "INCAR"
        previous_incar = incar_path.read_bytes()
        script = self.work / "vasp6.1.0.sh"
        previous_script = script.read_bytes()
        mesh = self.input_file("KPOINTS", "existing mesh\n")
        potentials = self.input_file("POTCAR", "existing potentials\n")
        self.preparation_config("[slurm]\nntasks = 16\n")
        for answer in ("", "y"):
            with self.subTest(answer=answer):
                output = self.task("11", "2", answer, local_config=True)
                self.assert_prompts(output, 2)
                self.assertEqual(output.count("[y/N]"), 1)
                self.assertIn("发现 2 个已有文件（INCAR、vasp6.1.0.sh），是否覆盖？", output)
                self.assertEqual(poscar.read_bytes(), FIXED.encode())
                self.assertEqual(mesh.read_bytes(), b"existing mesh\n")
                self.assertEqual(potentials.read_bytes(), b"existing potentials\n")
                if not answer:
                    self.assertEqual(incar_path.read_bytes(), previous_incar)
                    self.assertEqual(script.read_bytes(), previous_script)
                else:
                    self.assertEqual(incar.load(incar_path)["ISIF"], "3")
                    self.assertIn("#SBATCH --ntasks=16\n", self.assert_lf(script))
                    self.assertIn("非频率计算跳过重新固定", output)

    def test_single_vasp_fixes_existing_unfixed_poscar_without_overwrite_prompt(self):
        self.preparation_config()
        poscar = self.input_file("POSCAR")
        output = self.task("11", "", local_config=True)
        self.assert_prompts(output, 1)
        self.assertNotIn("[y/N]", output)
        self.assertIn("POSCAR(已由 VASPKIT 固定)", output)
        self.assertEqual(self.assert_lf(poscar), FIXED)
        self.assert_no_fix_artifacts(self.work)
        self.assertTrue((self.work / "vasp6.1.0.sh").is_file())

    def test_single_vasp_freq_replaces_opt_flags_on_alloy_with_adsorbate(self):
        self.input_file("vasp-batch.ini", """[tools]
vaspkit = missing-vaspkit-for-tests
[kpoints]
enabled = no
[potcar]
enabled = no
""")
        header = "Alloy with adsorbate\n1.0\n3 0 0\n0 3 0\n0 0 9\nCu Fe C O\n2 1 1 1\nSelective dynamics\nDirect\n"
        poscar = self.input_file("POSCAR", header + (
            "0 0 0 F F F\n0 0 .5 T T T\n.5 0 .6 T T T\n.5 .5 .7 F F F\n0 .5 .8 T T T\n"
        ))
        result = self.menu_cli("11", "5", env={"VASP_BATCH_CONFIG": ""})
        self.assert_success(result)
        self.assertEqual(self.assert_lf(poscar), header + (
            "0 0 0 F F F\n0 0 .5 F F F\n.5 0 .6 F F F\n.5 .5 .7 T T T\n0 .5 .8 T T T\n"
        ))
        self.assertEqual(result.stdout.count("频率固定:"), 1)
        self.assertIn("提示: 频率固定: 已固定基底 3 个原子（Cu, Fe），放开吸附物 2 个原子（C, O）", result.stdout)
        self.assertIn("POSCAR(已固定)", result.stdout)
        self.assertEqual(incar.load(self.work / "INCAR")["IBRION"], "5")
        self.assert_no_fix_artifacts(self.work)

    def test_legacy_fix_outputs_do_not_prompt_or_block_fixing(self):
        self.preparation_config()
        poscar = self.input_file("POSCAR")
        legacy = [self.input_file(name, "old fix\n") for name in ("POSCAR_FIX", "POSCAR_FIX.vasp")]
        output = self.task("11", "", local_config=True)
        self.assert_prompts(output, 1)
        self.assertNotIn("[y/N]", output)
        self.assertEqual(self.assert_lf(poscar), FIXED)
        for path in legacy:
            self.assertEqual(self.assert_lf(path), "old fix\n")
        self.assertFalse((self.work / "POSCAR.unfixed").exists())
        self.assertEqual(list(self.work.glob(".vaspkit-*")), [])

    def test_declining_overwrite_protects_poscar_when_fixing(self):
        self.preparation_config()
        poscar = self.input_file("POSCAR")
        existing = self.input_file("INCAR", "existing input\n")
        output = self.task("11", "", "", local_config=True)
        self.assert_prompts(output, 2)
        self.assertEqual(output.count("[y/N]"), 1)
        self.assertIn("发现 1 个已有文件（INCAR），是否覆盖？", output)
        self.assertIn("保留 INCAR", output)
        self.assertEqual(self.assert_lf(poscar), POSCAR)
        self.assertEqual(self.assert_lf(existing), "existing input\n")
        self.assert_no_fix_artifacts(self.work)
        self.assertTrue((self.work / "vasp6.1.0.sh").is_file())

    def test_single_neb_converts_cif_and_uses_default_images_and_vtst(self):
        self.preparation_config()
        self.input_file("INI.CIF", "opaque CIF\n")
        self.input_file("Fin", POSCAR.replace("Iron oxide", "final"))
        self.input_file("POSCAR_FS", "wrong fallback\n")
        output = self.task("11", "7", "", local_config=True)
        self.assert_prompts(output, 2)
        self.assertIn("NEB 插点数 [默认 4]", output)
        self.assertEqual(incar.load(self.work / "INCAR")["IMAGES"], "4")
        self.assertEqual(self.assert_lf(self.work / "00/POSCAR"), POSCAR)
        self.assertTrue(self.assert_lf(self.work / "05/POSCAR").startswith("final\n"))
        self.assert_neb_movie(self.work, 4)
        self.assertIn("#SBATCH --ntasks=28\n", self.assert_lf(self.work / "vtst_vasp6.1.0.sh"))
        self.assertFalse((self.work / "vasp6.1.0.sh").exists())
        self.assert_no_fix_artifacts(self.work)
        for index in range(6):
            self.assert_no_fix_artifacts(self.work / "{:02d}".format(index))

    def test_batch_vasp_reads_mixed_input_files_and_directories(self):
        self.preparation_config()
        self.input_file("iNpUt/alpha.VASP")
        self.input_file("iNpUt/beta.CIF", "opaque CIF\n")
        self.input_file("iNpUt/job space/POSCAR", FIXED)
        self.input_file("iNpUt/subdir/candidate.cif", "opaque CIF\n")
        self.input_file("iNpUt/ignored/nested/POSCAR")
        self.input_file("elsewhere/POSCAR")
        output = self.task("12", "", local_config=True)
        self.assert_prompts(output, 1)
        self.assertIn("INCAR: 成功 4，跳过 0，失败 0", output)
        self.assertIn("非频率计算跳过重新固定", output)
        for name in ("alpha", "beta", "job space", "subdir"):
            job = self.work / name
            self.assertEqual(self.assert_lf(job / "POSCAR"), FIXED)
            self.assertTrue((job / "POTCAR").is_file())
            self.assert_no_fix_artifacts(job)
        self.assertEqual(self.script_arguments("sub_vasp.sh"), ["./alpha", "./beta", "./job space", "./subdir"])
        self.assertIn("#SBATCH --ntasks=28\n", self.assert_lf(self.work / "sub_vasp.sh"))
        self.assertFalse((self.work / "iNpUt/alpha").exists())
        self.assertFalse((self.work / "elsewhere/INCAR").exists())
        self.assertFalse((self.work / "ignored").exists())

    def test_batch_missing_or_empty_input_exits_menu(self):
        for hint in ("未找到 ./Input/ 文件夹", "./Input/ 中没有可用结构"):
            result = self.menu_cli("1", "12", "")
            self.assert_success(result)
            self.assert_prompts(result.stdout, 3)
            self.assertIn(hint, result.stdout)
            self.input_file("Input/notes.txt", "nothing to prepare\n")
        self.assertFalse((self.work / "sub_vasp.sh").exists())

    def test_conflicting_input_names_do_not_modify_targets(self):
        self.input_file("Input/job.vasp")
        self.input_file("Input/job.cif", "opaque CIF\n")
        result = self.menu_cli("", args=("-t", "12"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("job.vasp", result.stderr)
        self.assertIn("job.cif", result.stderr)
        self.assertFalse((self.work / "job").exists())

    def test_batch_vasp_overwrite_is_one_confirmation_and_leaves_other_jobs_alone(self):
        first, untouched = [self.calculation(name) for name in ("one", "untouched")]
        self.input_file("Input/one.vasp", FIXED)
        self.input_file("Input/two.vasp")
        original = (first / "INCAR").read_bytes()
        for answer in ("", "y"):
            with self.subTest(answer=answer):
                output = self.task("12", "", answer)
                self.assert_prompts(output, 2)
                self.assertEqual(output.count("[y/N]"), 1)
                self.assertIn("one/INCAR", output.split("是否覆盖？")[0])
                self.assertEqual((untouched / "INCAR").read_bytes(), original)
                self.assertEqual(self.script_arguments("sub_vasp.sh"), ["./one", "./two"])
                self.assertEqual((first / "POSCAR").read_bytes(), (FIXED if answer else POSCAR).encode())
                if not answer:
                    self.assertEqual((first / "INCAR").read_bytes(), original)

    def test_batch_neb_accepts_cif_and_legacy_pairs_and_guards_fixed_images(self):
        path = self.preparation_config()
        self.input_file("Input/cif/INI.CIF", "opaque CIF\n")
        self.input_file("Input/cif/fin.vasp")
        self.input_file("Input/fixed/ini.vasp", FIXED)
        self.input_file("Input/fixed/POSCAR_FS", FIXED)
        self.input_file("Input/incomplete/ini.vasp")
        output = self.task("12", "7", "2", local_config=True)
        self.assert_prompts(output, 2)
        self.assertIn("检测到 2 个子目录", output)
        self.assertIn("00..03/POSCAR", output)
        self.assertIn("非频率计算跳过重新固定 (01/POSCAR)", output)
        self.assertEqual(output.count("提示: 自旋设置: 含磁性元素（Fe），已设 ISPIN=2, MAGMOM=1*4 1*0"), 2)
        for name in ("cif", "fixed"):
            job = self.work / name
            tags = incar.load(job / "INCAR")
            self.assertEqual([tags[key] for key in ("IMAGES", "SPRING", "LCLIMB")], ["2", "-3", ".FALSE."])
            self.assertEqual((tags["ISPIN"], tags["MAGMOM"]), ("2", "1*4 1*0"))
            self.assertEqual(self.assert_lf(job / "ini.vasp"), POSCAR if name == "cif" else FIXED)
            self.assertEqual(self.assert_lf(job / "fin.vasp"), POSCAR if name == "cif" else FIXED)
            self.assertTrue((job / "KPOINTS").is_file())
            self.assertTrue((job / "POTCAR").is_file())
            self.assert_neb_movie(job, int(tags["IMAGES"]))
            for index in range(4):
                image = job / "{:02d}".format(index)
                self.assert_no_fix_artifacts(image)
                self.assertEqual((image / "POSCAR").read_bytes(), (FIXED if name == "fixed" or index in (1, 2)
                                                                 else POSCAR).encode())
        self.assertFalse((self.work / "incomplete").exists())
        self.assertEqual(self.script_arguments("sub_vasp.sh"), ["--vtst", "./cif", "./fixed"])
        script = self.assert_lf(self.work / "sub_vasp.sh")
        self.assertIn("#SBATCH --ntasks=28\n", script)
        self.assertIn(str(path), script)
        self.assertEqual(list(self.work.rglob(".vaspkit-*")), [])

    def test_neb_menu_preserves_existing_movie_when_overwrite_is_declined(self):
        self.preparation_config()
        movie = self.input_file("movie.xyz", "previous movie\n")
        for index in range(6):
            self.input_file("{:02d}/POSCAR".format(index), FIXED)
        result = self.menu_cli("11", "7", "", "", env={"VASP_BATCH_CONFIG": ""})
        self.assert_success(result)
        self.assert_prompts(result.stdout, 4)
        self.assertIn("发现 1 个已有文件（movie.xyz），是否覆盖？", result.stdout)
        self.assertEqual(self.assert_lf(movie), "previous movie\n")

    def test_batch_dimer_uses_vtst_without_image_prompt(self):
        self.input_file("Input/job/POSCAR")
        output = self.task("12", "8")
        self.assert_prompts(output, 1)
        self.assertEqual(self.script_arguments("sub_vasp.sh"), ["--vtst", "./job"])
        self.assertEqual(incar.load(self.work / "job/INCAR")["IBRION"], "3")

    def test_single_lobster_with_default_then_custom_window_and_pairs(self):
        self.input_file("POSCAR")
        output = self.task("21", "", "")
        self.assert_prompts(output, 2)
        path = self.work / "lobsterin"
        self.assertIn("COHPstartEnergy -15\nCOHPendEnergy 5", self.assert_lf(path))
        self.assertIn("cohpGenerator ", self.assert_lf(path))
        script = self.assert_lf(self.work / "sub_lobster.sh")
        self.assertIn("#SBATCH --ntasks=1\n", script)
        self.assertIn("#SBATCH --cpus-per-task=28\n", script)
        output = self.task("21", "-8 2", "1-2 3-4", "y")
        self.assert_prompts(output, 3)
        written = self.assert_lf(path)
        self.assertIn("COHPstartEnergy -8\nCOHPendEnergy 2", written)
        self.assertIn("cohpBetween atom 1 atom 2\ncohpBetween atom 3 atom 4", written)
        self.assertNotIn("cohpGenerator ", written)

    def test_batch_lobster_scans_all_three_input_types_automatically(self):
        self.input_file("pos/POSCAR")
        self.input_file("pot/POTCAR", "TITEL = PAW_PBE Fe_pv\n")
        self.input_file("wave/WAVECAR", "example\n")
        self.input_file("input/POSCAR")
        self.input_file("dist/POSCAR")
        self.input_file("pos/lobsterin", "old\n")
        self.input_file("sub_lobster.sh", "old script\n")
        output = self.task("22", "", "", "y")
        self.assert_prompts(output, 3)
        self.assertIn("检测到 3 个子目录: pos、pot、wave", output)
        self.assertEqual(output.count("[y/N]"), 1)
        self.assertIn("! Elements: Fe O", self.assert_lf(self.work / "pos/lobsterin"))
        self.assertIn("! Elements: Fe", self.assert_lf(self.work / "pot/lobsterin"))
        self.assertIn("cohpGenerator ", self.assert_lf(self.work / "wave/lobsterin"))
        self.assertFalse((self.work / "input/lobsterin").exists())
        self.assertFalse((self.work / "dist/lobsterin").exists())
        self.assertEqual(self.script_arguments("sub_lobster.sh"), ["./pos", "./pot", "./wave"])

    def test_vasp_summary_icohp_and_extraction_run_without_prompts(self):
        self.calculation()
        self.input_file("job/OUTCAR", "energy(sigma->0) = -12.5\n" + TIMING)
        self.input_file("job/vasp_completed_at.txt", "2026-12-04T07:00:00+00:00\n")
        self.input_file("job/CONTCAR")
        self.input_file("job/ICOHPLIST.lobster", "1 Fe1 O2 2.1 0 0 0 -1.5\n")
        self.input_file("job/lobsterout", "finished in 2 s\n")
        for code in ("31", "32", "33"):
            self.assert_prompts(self.task(code), 0)
        row, = self.csv_rows("result.csv")
        self.assertEqual((row["Status"], row["Energy(eV)"], row["Runtime(h)"], row["CompletedAt"]),
                         ("FINISHED", "-12.5", "1.000", "2026-12-04T07:00:00+00:00"))
        row, = self.csv_rows("icohp_summary.csv")
        self.assertEqual((row["Atom1"], row["Atom2"], row["ICOHP_total(eV)"]), ("Fe1", "O2", "-1.5"))
        self.assertEqual(self.assert_lf(self.work / "CONTCARs/job.vasp"), POSCAR)

    def test_empty_results_menu_still_writes_both_csv_headers(self):
        for code in ("31", "32"):
            with self.subTest(code=code):
                result = self.menu_cli(code)
                self.assert_success(result)
                self.assert_prompts(result.stdout, 1)
        self.assertEqual(self.csv_rows("result.csv"), [])
        self.assertEqual(self.csv_rows("icohp_summary.csv"), [])
