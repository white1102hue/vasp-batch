from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from support import POSCAR, WorkspaceTest, put
from vasp_batch import config, incar, prep


FIXED = POSCAR.replace("Direct\n0 0 0\n0.5 0.5 0.5\n",
                       "Selective dynamics\nDirect\n0 0 0 F F F\n0.5 0.5 0.5 T T T\n")
FIX_MODES_132 = """VASPKIT Standard Edition 1.3.2
 =============== Fixed Modes ===============
 1) Fix atoms (FFF) by Layers
 2) Fix atoms (FFF) by Heights
 0) Quit
 ------------>>
"""
FIX_MODES_151 = """VASPKIT Standard Edition 1.5.1
 =============== Fixed Modes ===============
 1) Fix Atoms by Atomic Indexes/Labels
 2) Fix Atoms by Layers
 3) Fix Atoms by Heights
 0) Quit
 ------------>>
"""
FE4O6 = POSCAR.replace("1 1\nDirect\n", "4 6\nDirect\n") + "0.25 0.25 0.25\n" * 8
CU8O2 = FE4O6.replace("Fe O\n4 6\n", "Cu O\n8 2\n")


class PreparationTests(WorkspaceTest):
    def setUp(self):
        super().setUp()
        self.settings = config.load_config(self.work / "config.ini")
        self.settings["tools"].update(vaspkit="missing-vaspkit-for-tests", nebmake="missing-nebmake-for-tests")
        self.poscar = self.work / "POSCAR"
        self.kpoints = self.work / "KPOINTS"
        self.potcar = self.work / "POTCAR"

    def mock_vaspkit(self, contents):
        self.settings["tools"]["vaspkit"] = self.mock_command("mock vaspkit.py", contents)

    def test_structure_priority_and_conflicts(self):
        a = put(self.work / "a.CIF", "opaque CIF\n")
        b = put(self.work / "b.cif", "another opaque CIF\n")
        with self.assertRaisesRegex(ValueError, r"a\.CIF.*b\.cif.*Input/"):
            prep.resolve_structure_to_poscar(self.work, self.settings)
        vasp_source = self.work / "source.VaSp"
        original = POSCAR.rstrip().replace("\n", "\r\n").encode()
        vasp_source.write_bytes(original)
        self.assertEqual(prep.resolve_structure_to_poscar(self.work, self.settings), self.poscar)
        self.assertEqual(self.poscar.read_bytes(), POSCAR.encode())
        self.assertEqual(vasp_source.read_bytes(), original)
        second = put(self.work / "second.vasp", FIXED)
        self.assertEqual(prep.structure_source(self.work), self.poscar)
        prep.resolve_structure_to_poscar(self.work, self.settings, source=second)
        self.assertEqual(self.poscar.read_bytes(), POSCAR.encode())
        prep.resolve_structure_to_poscar(self.work, self.settings, source=second, force=True)
        self.assertEqual(self.poscar.read_bytes(), FIXED.encode())
        self.poscar.unlink()
        with self.assertRaisesRegex(ValueError, r"second\.vasp.*source\.VaSp.*Input/"):
            prep.resolve_structure_to_poscar(self.work, self.settings)
        self.assertTrue(a.is_file() and b.is_file())

    def test_explicit_poscar_copies_and_normalizes_only_the_destination(self):
        target = self.work / "new directory"
        original = POSCAR.rstrip().replace("\n", "\r").encode()
        self.poscar.write_bytes(original)
        path = prep.resolve_structure_to_poscar(target, self.settings, source=self.poscar)
        self.assertEqual(path.read_bytes(), POSCAR.encode())
        self.assertEqual(self.poscar.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "找不到 POSCAR"):
            prep.resolve_structure_to_poscar(self.work / "missing", self.settings)

    def test_cif_105_conversion_and_always_cleans_staging(self):
        source = put(self.work / "structure with spaces.CiF", "opaque CIF\n")
        with self.assertRaisesRegex(ValueError, "VASPKIT unavailable"):
            prep.resolve_structure_to_poscar(self.work, self.settings)
        self.mock_vaspkit(r"""import sys
from pathlib import Path
assert Path.cwd().name.startswith('.vaspkit-')
assert sys.stdin.buffer.read() == b'105\nstructure.cif\n\n'
assert Path('structure.cif').read_bytes() == b'opaque CIF\n'
Path('POSCAR').write_bytes({!r})
Path('auxiliary').touch()
""".format(POSCAR.rstrip().replace("\n", "\r\n").encode()))
        self.assertEqual(prep.resolve_structure_to_poscar(self.work, self.settings), self.poscar)
        self.assertEqual(self.poscar.read_bytes(), POSCAR.encode())
        self.assertEqual(source.read_bytes(), b"opaque CIF\n")
        self.assertFalse((self.work / "auxiliary").exists())
        self.assertEqual(list(self.work.glob(".vaspkit-*")), [])
        for command, message in (("raise SystemExit(7)\n", "exited with status 7"),
                                 ("pass\n", "task 105 did not write")):
            self.mock_vaspkit(command)
            with self.assertRaisesRegex(ValueError, message):
                prep.resolve_structure_to_poscar(self.work, self.settings, source=source, force=True)
            self.assertEqual(self.poscar.read_bytes(), POSCAR.encode())
            self.assertEqual(list(self.work.glob(".vaspkit-*")), [])

    def test_vaspkit_102_mesh_spacing_and_gamma_only(self):
        put(self.poscar, POSCAR)
        self.mock_vaspkit("""import sys
from pathlib import Path
request = sys.stdin.buffer.read()
assert request.startswith(b'102\\n') and b'\\r' not in request
assert Path('POSCAR').is_file()
Path('KPOINTS').write_bytes(request.replace(b'\\n', b'\\r\\n').rstrip())
Path('POTCAR').write_bytes(b'POTCAR side output\\n')
""")
        cfg = self.settings["kpoints"]
        cfg.update(scheme="1", kspacing="0.08", dos_kspacing="0.025")
        for calc_type, gamma_only, expected in (
            ("opt", "no", b"102\n1\n0.08\n"),
            ("dos", "no", b"102\n1\n0.025\n"),
            ("icohp", "no", b"102\n1\n0.025\n"),
            ("opt", "yes", b"102\n1\n0\n"),
        ):
            with self.subTest(calc_type=calc_type, gamma_only=gamma_only):
                cfg["gamma_only"] = gamma_only
                result = prep.generate_kpoints(self.work, calc_type, self.settings)
                self.assertEqual(result, prep.Preparation(created=[self.kpoints]))
                self.assertEqual(self.kpoints.read_bytes(), expected)
        self.assertFalse(self.potcar.exists())
        self.assertEqual(list(self.work.glob(".vaspkit-*")), [])

    def test_disabled_outputs_and_positive_kspacing_do_not_resolve_tools(self):
        with patch.object(prep, "tool_command") as tool:
            result = prep.generate_kpoints(self.work, "opt", self.settings, incar_tags={"KSPACING": ".15"})
            self.assertEqual(result, prep.Preparation())
            self.settings["kpoints"]["enabled"] = "no"
            self.settings["potcar"]["enabled"] = "no"
            self.assertEqual(prep.generate_kpoints(self.work, "opt", self.settings), prep.Preparation())
            self.assertEqual(prep.generate_potcar(self.work, self.settings), prep.Preparation())
            tool.assert_not_called()
        self.assertFalse(self.kpoints.exists())
        self.assertFalse(self.potcar.exists())

    def test_vaspkit_102_and_103_use_alternate_poscar_and_remove_scratch(self):
        image = self.work / "00"
        image.mkdir()
        alternate = put(image / "POSCAR", "opaque structure for tools\n")
        self.mock_vaspkit("""import sys
from pathlib import Path
cwd = Path.cwd()
assert cwd.name.startswith('.vaspkit-') and (cwd.parent / '00').is_dir()
assert Path('POSCAR').read_bytes() == b'opaque structure for tools\\n'
request = sys.stdin.buffer.read()
if request == b'102\\n2\\n0.035\\n':
    Path('KPOINTS').write_bytes(b'vaspkit KPOINTS\\r\\n')
elif request == b'103\\n':
    Path('POTCAR').write_bytes(b'vaspkit POTCAR\\r')
else:
    raise ValueError(request)
""")
        summary = prep.generate_kpoints(self.work, "neb", self.settings, poscar_path=alternate)
        self.assertEqual(summary, prep.Preparation(created=[self.kpoints]))
        summary = prep.generate_potcar(self.work, self.settings, poscar_path=alternate)
        self.assertEqual(summary, prep.Preparation(created=[self.potcar]))
        self.assertEqual(self.kpoints.read_bytes(), b"vaspkit KPOINTS\n")
        self.assertEqual(self.potcar.read_bytes(), b"vaspkit POTCAR\n")
        self.assertFalse(self.poscar.exists())
        self.assertEqual(list(self.work.glob(".vaspkit-*")), [])

    def test_prepare_vasp_reuses_nonempty_kpoints_and_potcar_when_switching_types(self):
        put(self.poscar, POSCAR)
        mesh, potentials = b"existing mesh\r\n", b"existing potentials\r\n"
        self.kpoints.write_bytes(mesh)
        self.potcar.write_bytes(potentials)
        for calc_type, force in (("single", False), ("dos", True)):
            with self.subTest(calc_type=calc_type, force=force):
                with patch.object(prep, "tool_command") as tool:
                    result = prep.prepare_vasp_directory(self.work, calc_type, self.settings,
                                                         ntasks=28, force=force)
                    tool.assert_not_called()
                self.assertEqual(result.created, [self.work / "INCAR"])
                self.assertEqual(self.kpoints.read_bytes(), mesh)
                self.assertEqual(self.potcar.read_bytes(), potentials)

    def test_prepare_vasp_regenerates_only_the_empty_input(self):
        self.mock_vaspkit("""import sys
from pathlib import Path
request = sys.stdin.buffer.read()
if request == b'102\\n2\\n0.035\\n':
    Path('KPOINTS').write_bytes(b'generated mesh\\n')
    Path('POTCAR').write_bytes(b'POTCAR side output\\n')
elif request == b'103\\n':
    Path('POTCAR').write_bytes(b'generated potentials\\n')
else:
    raise ValueError(request)
""")
        for name, other, generated in (
            ("KPOINTS", "POTCAR", b"generated mesh\n"),
            ("POTCAR", "KPOINTS", b"generated potentials\n"),
        ):
            with self.subTest(empty=name):
                directory = self.work / name
                directory.mkdir()
                put(directory / "POSCAR", POSCAR)
                empty, existing = directory / name, directory / other
                empty.write_bytes(b"")
                existing.write_bytes(b"existing input\n")

                result = prep.prepare_vasp_directory(directory, "single", self.settings, ntasks=28)

                self.assertEqual(result.created, [directory / "INCAR", empty])
                self.assertEqual(empty.read_bytes(), generated)
                self.assertEqual(existing.read_bytes(), b"existing input\n")

    def test_alternate_poscar_scratch_is_cleaned_after_failure(self):
        alternate = put(self.work / "structure", POSCAR)
        put(self.kpoints, "existing mesh\n")
        self.mock_vaspkit("""from pathlib import Path
assert Path.cwd().name.startswith('.vaspkit-')
Path('KPOINTS').write_bytes(b'failed output\\n')
print('Could not generate KPOINTS')
print('mock failure')
raise SystemExit(7)
""")
        result = prep.generate_kpoints(self.work, "opt", self.settings, poscar_path=alternate)
        self.assertEqual(result.created, [])
        self.assertIn("exited with status 7: Could not generate KPOINTS\nmock failure", result.notes[0])
        self.assertEqual(self.kpoints.read_bytes(), b"existing mesh\n")
        self.assertEqual(list(self.work.glob(".vaspkit-*")), [])

    def mock_fix(self, expected, *, menu=FIX_MODES_132, output="POSCAR_FIX"):
        self.mock_vaspkit("""import sys
from pathlib import Path
assert Path.cwd().name.startswith('.vaspkit-')
poscar = Path('POSCAR').read_bytes()
assert b'\\r' not in poscar and poscar.endswith(b'\\n')
data = sys.stdin.buffer.read()
if data == b'402\\n1\\n0\\n':
    print({menu!r})
    raise SystemExit(7)
assert data == {expected!r}, data
Path({output!r}).write_bytes({fixed!r})
""".format(menu=menu, expected=expected.encode("utf-8"), output=output,
           fixed=FIXED.replace("\n", "\r\n").rstrip().encode("utf-8")))

    def assert_no_fix_artifacts(self, directory):
        for name in ("POSCAR.unfixed", "POSCAR_FIX", "POSCAR_FIX.vasp"):
            self.assertFalse((directory / name).exists(), directory / name)
        self.assertEqual(list(directory.glob(".vaspkit-*")), [])

    def test_vaspkit_402_atomically_replaces_poscar_and_cleans_staging(self):
        self.poscar.write_bytes(POSCAR.rstrip().replace("\n", "\r\n").encode())
        cfg = self.settings["fix_atoms"]
        cfg.update(bottom_layers="1", layer_tol="0.25")
        self.mock_fix("402\n1\n1\n0.25\n1\n1-3\n")
        for attempt in (1, 2):
            with self.subTest(attempt=attempt), patch.object(prep, "atomic_write", wraps=config.atomic_write) as write:
                self.assertEqual(prep.fix_atoms(self.work, cfg), self.poscar)
                write.assert_called_with(self.poscar, FIXED.encode())
                self.assertEqual(self.poscar.read_bytes(), FIXED.encode())
                self.assert_no_fix_artifacts(self.work)

    def test_vaspkit_402_modern_layers_convert_tolerance_and_record_poscar(self):
        original = POSCAR.replace("1.0\n3 0 0\n0 3 0\n0 0 3", "2.0\n3 0 0\n0 3 0\n0 3 4")
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        for layers, spec in (("2", "1-2"), ("1", "1")):
            with self.subTest(layers=layers):
                put(self.poscar, original)
                self.settings["fix_atoms"]["bottom_layers"] = layers
                self.mock_fix("402\n1\n2\n0.05\n{}\n1-3\n".format(spec), menu=FIX_MODES_151, output="POSCAR_FIX.vasp")
                result = prep.prepare_vasp_directory(self.work, "opt", self.settings, ntasks=28, force=True)
                self.assertEqual(result.fixed, [self.poscar])
                self.assertEqual(result.created, [self.work / "INCAR", self.poscar])
                self.assertEqual(self.poscar.read_bytes(), FIXED.encode())
                self.assert_no_fix_artifacts(self.work)

    def test_vaspkit_402_heights_for_both_menus_and_fallback(self):
        for menu, output, coord, expected in (
            (FIX_MODES_132, "POSCAR_FIX", "fractional", "402\n1\n2\n0 0.5\n1\n1-3\n"),
            (FIX_MODES_151, "POSCAR_FIX.vasp", "cartesian", "402\n1\n3\n0 0.5\n2\n1-3\n"),
            ("", "POSCAR_FIX", "fractional", "402\n1\n2\n0 0.5\n1\n1-3\n"),
        ):
            with self.subTest(coord=coord, has_menu=bool(menu)):
                put(self.poscar, POSCAR)
                self.settings["fix_atoms"].update(mode="heights", height_coord=coord)
                self.mock_fix(expected, menu=menu, output=output)
                self.assertEqual(prep.fix_atoms(self.work, self.settings), self.poscar)
                self.assertEqual(self.poscar.read_bytes(), FIXED.encode())
                self.assert_no_fix_artifacts(self.work)

    def test_poscar_c_length_uses_volume_for_negative_scale_and_rejects_bad_lattices(self):
        header = "POSCAR\n-288\n3 0 0\n0 3 0\n0 3 4\n"
        self.assertAlmostEqual(prep._poscar_c_length(put(self.poscar, header)), 10.0)
        for invalid in (header.replace("-288", "0"), header.replace("0 3 4", "0 3"),
                        header.replace("0 3 4", "0 3 0"), header.replace("0 3 4", "0 3 nan")):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Invalid POSCAR"):
                prep._poscar_c_length(put(self.poscar, invalid))

    def test_vaspkit_402_alternate_poscar_and_no_menu_fallback(self):
        path = put(self.work / "structure file", POSCAR)
        self.mock_fix("402\n1\n0.5\n2\n", menu="")
        self.assertEqual(prep.fix_atoms(self.work, self.settings, poscar_path=path), path)
        self.assertEqual(path.read_bytes(), FIXED.encode())
        self.assertFalse(self.poscar.exists())
        self.assert_no_fix_artifacts(self.work)

    def test_vaspkit_402_custom_stdin_skips_probe(self):
        directory = self.work / "images"
        directory.mkdir()
        path = put(directory / "structure file", POSCAR)
        cfg = self.settings["fix_atoms"]
        cfg["custom_stdin"] = "402; 3; {poscar}; ; {layer_tol}; {bottom_layers}; {z_min} {z_max}"
        self.mock_fix("402\n3\n{}\n\n0.5\n2\n0.0 0.5\n".format(path.resolve()))
        with patch.object(prep, "_probe_fix_modes") as probe:
            self.assertEqual(prep.fix_atoms(self.work, self.settings, poscar_path=path, calc_type="freq"), path)
            probe.assert_not_called()
        self.assertEqual(path.read_bytes(), FIXED.encode())
        self.assertFalse(self.poscar.exists())
        self.assert_no_fix_artifacts(self.work)
        self.assert_no_fix_artifacts(directory)

    def test_vaspkit_402_rejects_stale_output_before_replacing_poscar(self):
        put(self.poscar, POSCAR)
        stale = put(self.work / "POSCAR_FIX", "old output\n")
        stale_vasp = put(self.work / "POSCAR_FIX.vasp", "old VASP output\n")
        self.mock_vaspkit("""from pathlib import Path
assert Path.cwd().name.startswith('.vaspkit-')
Path('POSCAR_FIX').touch()
""")
        with self.assertRaisesRegex(ValueError, r"did not write .*POSCAR_FIX or .*POSCAR_FIX\.vasp"):
            prep.fix_atoms(self.work, self.settings)
        self.assertEqual(self.poscar.read_bytes(), POSCAR.encode())
        self.assertEqual(stale.read_bytes(), b"old output\n")
        self.assertEqual(stale_vasp.read_bytes(), b"old VASP output\n")
        self.assertFalse((self.work / "POSCAR.unfixed").exists())
        self.assertEqual(list(self.work.glob(".vaspkit-*")), [])

    def test_atom_fix_respects_apply_types_and_override(self):
        put(self.poscar, POSCAR)
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        cfg = self.settings["fix_atoms"]
        cfg.update(enabled="yes", apply_types="freq, neb")
        summary = prep.prepare_vasp_directory(self.work, "opt", self.settings, ntasks=28)
        self.assertFalse(summary.fixed)
        summary = prep.prepare_vasp_directory(self.work, "freq", self.settings, ntasks=28,
                                              force=True, fix_atoms_override=False)
        self.assertFalse(summary.fixed)
        self.assertEqual(self.poscar.read_bytes(), POSCAR.encode())
        self.assert_no_fix_artifacts(self.work)
        cfg["enabled"] = "no"
        summary = prep.prepare_vasp_directory(self.work, "freq", self.settings, ntasks=28,
                                              force=True, fix_atoms_override=True)
        self.assertEqual(summary.fixed, [self.poscar])
        self.assertEqual(summary.created, [self.work / "INCAR", self.poscar])
        self.assertIn("频率固定: 已固定基底 1 个原子（Fe），放开吸附物 1 个原子（O）", summary.notes)
        self.assertEqual(self.poscar.read_bytes(), FIXED.encode())
        self.assert_no_fix_artifacts(self.work)

    def test_opt_fixes_unfixed_poscar_by_default(self):
        put(self.poscar, POSCAR)
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        self.mock_fix("402\n1\n1\n0.5\n2\n1-3\n")

        summary = prep.prepare_vasp_directory(self.work, "opt", self.settings, ntasks=28)

        self.assertEqual(summary.fixed, [self.poscar])
        self.assertEqual(self.poscar.read_bytes(), FIXED.encode())
        self.assert_no_fix_artifacts(self.work)

    def test_selective_dynamics_header_for_vasp4_and_vasp5(self):
        for text in (FIXED, FIXED.replace("Fe O\n", "").replace("Selective dynamics", " s  ! fixed"),
                     FIXED.replace("Selective dynamics", "  sElEcTiVe\tDYNAMICS  ")):
            put(self.poscar, text)
            self.assertTrue(prep.has_selective_dynamics(self.poscar))
        for text in (POSCAR, POSCAR.replace("Iron oxide", "Selective dynamics"), "s\n"):
            put(self.poscar, text)
            self.assertFalse(prep.has_selective_dynamics(self.poscar))

    def test_already_fixed_structure_is_untouched_except_for_freq(self):
        original = FIXED.replace("F F F", "T F T").encode()
        self.poscar.write_bytes(original)
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        with patch.object(prep, "tool_command") as tool:
            with redirect_stdout(StringIO()) as output:
                self.assertIsNone(prep.fix_atoms(self.work, self.settings, calc_type="opt"))
            self.assertEqual(output.getvalue(), prep.SELECTIVE_NOTE + "\n")
            summary = prep.prepare_vasp_directory(self.work, "opt", self.settings, ntasks=28)
            tool.assert_not_called()
        self.assertIn(prep.SELECTIVE_NOTE, summary.notes)
        self.assertEqual(summary.fixed, [])
        self.assertEqual(self.poscar.read_bytes(), original)
        self.assert_no_fix_artifacts(self.work)
        for mode in ("elements", "vaspkit"):
            with self.subTest(mode=mode):
                self.poscar.write_bytes(original)
                self.settings["fix_atoms"]["freq_mode"] = mode
                if mode == "vaspkit":
                    self.mock_fix("402\n1\n1\n0.5\n2\n1-3\n")
                summary = prep.prepare_vasp_directory(self.work, "freq", self.settings, ntasks=28, force=True)
                self.assertEqual(summary.fixed, [self.poscar])
                self.assertNotIn(prep.SELECTIVE_NOTE, summary.notes)
                self.assertEqual(any(note.startswith("频率固定:") for note in summary.notes), mode == "elements")
                self.assertEqual(self.poscar.read_bytes(), FIXED.encode())
                self.assert_no_fix_artifacts(self.work)

    def test_freq_fixes_all_alloy_layers_and_releases_adsorbate_elements(self):
        header = "Alloy with adsorbate\n1.0\n3 0 0\n0 3 0\n0 0 9\n Cu Fe C O H ! species\n2 2 1 1 2\n"
        original_rows = [
            "0  0\t0.0000 F F F ! bottom Cu",
            ".25 0 .5 T T T",
            "0 .25 0.100000 F F F",
            ".25 .25 .6 T F T",
            "0 0 .7 F F F",
            "0 0 .8 F T F # O",
            "0 .5 .9 T T T",
            ".5 0 .9000 F F F",
        ]
        put(self.poscar, header + "Selective dynamics\nDirect\n" + "\n".join(original_rows) + "\n")
        self.settings["fix_atoms"]["freq_free_elements"] = " h, o\tC "
        with patch.object(prep, "tool_command") as tool, redirect_stdout(StringIO()) as output:
            fixed = prep.fix_atoms(self.work, self.settings, calc_type="freq")
        tool.assert_not_called()
        self.assertEqual(fixed, self.poscar)
        self.assertEqual(output.getvalue(), "频率固定: 已固定基底 4 个原子（Cu, Fe），放开吸附物 4 个原子（C, O, H）\n")
        expected = header + "Selective dynamics\nDirect\n" + (
            "0 0 0.0000 F F F\n.25 0 .5 F F F\n0 .25 0.100000 F F F\n.25 .25 .6 F F F\n"
            "0 0 .7 T T T\n0 0 .8 T T T\n0 .5 .9 T T T\n.5 0 .9000 T T T\n"
        )
        self.assertEqual(self.poscar.read_bytes(), expected.encode())

    def test_fix_atoms_by_elements_keeps_cartesian_coordinates_and_replaces_old_flags(self):
        header = POSCAR.split("Direct\n")[0]
        original = header + " s # old tags\nCaRtEsIaN ! keep mode\n0 0 1.000! Fe\n.25 .5 2.0 F F F\n\n0 0 0"
        self.poscar.write_bytes(original.replace("\n", "\r\n").encode())
        prep.fix_atoms_by_elements(self.poscar, "O")
        expected = header + "Selective dynamics\nCaRtEsIaN ! keep mode\n0 0 1.000 F F F\n.25 .5 2.0 T T T\n"
        self.assertEqual(self.poscar.read_bytes(), expected.encode())

    def test_fix_atoms_by_elements_handles_all_fixed_and_all_free_structures(self):
        for species, counts, flags, expected_note in (
            ("Cu", "2", "F F F", "频率固定: 未检测到自由元素（H, C, N, O, S），已固定全部 2 个基底原子"),
            ("C O", "1 1", "T T T", "频率固定: 全部 2 个原子均为自由元素（C, O），已全部设为 T T T"),
        ):
            with self.subTest(species=species):
                structure = POSCAR.replace("Fe O\n1 1", species + "\n" + counts)
                put(self.poscar, structure)
                fixed, note = prep.fix_atoms_by_elements(self.poscar, self.settings["fix_atoms"]["freq_free_elements"])
                self.assertEqual((fixed, note), (self.poscar, expected_note))
                expected = structure.replace("Direct\n", "Selective dynamics\nDirect\n")
                expected = expected.replace("0 0 0\n", "0 0 0 " + flags + "\n")
                expected = expected.replace("0.5 0.5 0.5\n", "0.5 0.5 0.5 " + flags + "\n")
                self.assertEqual(self.poscar.read_bytes(), expected.encode())

    def test_vasp4_frequency_fix_failure_leaves_poscar_and_prepares_incar(self):
        original = POSCAR.replace("Fe O\n", "")
        put(self.poscar, original)
        message = "VASP 4 POSCAR has no element names; cannot fix atoms by element"
        with self.assertRaisesRegex(ValueError, message):
            prep.fix_atoms_by_elements(self.poscar, "O")
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        summary = prep.prepare_vasp_directory(self.work, "freq", self.settings, ntasks=28)
        self.assertIn("Atom fixing failed for POSCAR: " + message, summary.notes)
        self.assertEqual(summary.fixed, [])
        self.assertEqual(self.poscar.read_bytes(), original.encode())
        self.assertEqual(incar.load(self.work / "INCAR")["IBRION"], "5")

    def test_spin_uses_resolved_structure_and_respects_explicit_overrides(self):
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        source = put(self.work / "structure.vasp", FE4O6)
        path = self.work / "INCAR"
        summary = prep.prepare_vasp_directory(self.work, "single", self.settings, ntasks=28)
        tags = incar.load(path)
        self.assertEqual((tags["ISPIN"], tags["MAGMOM"]), ("2", "4*4 6*0"))
        self.assertIn("自旋设置: 含磁性元素（Fe），已设 ISPIN=2, MAGMOM=4*4 6*0", summary.notes)

        self.settings["vasp_gen"]["incar_overrides"] = "ispin=1; magmom=4*2 6*1"
        previous = path.read_bytes()
        with self.assertRaises(FileExistsError):
            prep.prepare_vasp_directory(self.work, "single", self.settings, ntasks=28, protect_existing=True)
        self.assertEqual(path.read_bytes(), previous)
        summary = prep.prepare_vasp_directory(self.work, "single", self.settings, ntasks=28, force=True)
        tags = incar.load(path)
        self.assertEqual((tags["ISPIN"], tags["MAGMOM"]), ("1", "4*2 6*1"))
        self.assertTrue(any("显式覆盖：ISPIN=1, MAGMOM=4*2 6*1" in note for note in summary.notes))
        self.assertEqual(source.read_bytes(), FE4O6.encode())

    def test_nonmagnetic_disabled_and_vasp4_spin_settings(self):
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"

        with self.subTest(name="default_override_nonmagnetic"):
            directory = self.work / "default_override_nonmagnetic"
            directory.mkdir()
            put(directory / "POSCAR", CU8O2)
            summary = prep.prepare_vasp_directory(directory, "single", self.settings, ntasks=28)
            tags = incar.load(directory / "INCAR")
            self.assertEqual(tags["ISPIN"], "2")
            self.assertNotIn("MAGMOM", tags)
            spin_notes = [note for note in summary.notes if note.startswith("自旋设置:")]
            self.assertEqual(spin_notes, ["自旋设置: 无磁性元素，已设 ISPIN=1（显式覆盖：ISPIN=2）"])

        self.settings["vasp_gen"]["incar_overrides"] = ""
        cases = (
            ("nonmagnetic", CU8O2, "yes", "1", "自旋设置: 无磁性元素，已设 ISPIN=1"),
            ("disabled", CU8O2, "no", "2", None),
            ("vasp4", CU8O2.replace("Cu O\n", ""), "yes", "2",
             "自旋设置: VASP 4 结构无元素名，保留模板 ISPIN"),
        )
        for name, structure, enabled, spin, expected_note in cases:
            with self.subTest(name=name):
                directory = self.work / name
                directory.mkdir()
                put(directory / "POSCAR", structure)
                self.settings["magnetism"]["enabled"] = enabled
                summary = prep.prepare_vasp_directory(directory, "single", self.settings, ntasks=28)
                tags = incar.load(directory / "INCAR")
                self.assertEqual(tags["ISPIN"], spin)
                self.assertNotIn("MAGMOM", tags)
                spin_notes = [note for note in summary.notes if note.startswith("自旋设置:")]
                self.assertEqual(spin_notes, [expected_note] if expected_note else [])

    def test_case_insensitive_spin_settings_with_custom_and_fallback_moments(self):
        put(self.poscar, FE4O6.replace("Fe O\n4 6\n", "pM fE O\n3 4 3\n"))
        cfg = self.settings["magnetism"]
        cfg.update(magnetic_elements="PM, fe", element_magmom="FE: -2.5", nonmagnetic_magmom="0.25")
        tags, note = prep.magnetism_overrides(self.poscar, self.settings)
        self.assertEqual(tags, {"ISPIN": "2", "MAGMOM": "3*3 4*-2.5 3*0.25"})
        self.assertIn("pM、fE", note)

        cfg["set_magmom"] = "no"
        tags, note = prep.magnetism_overrides(self.poscar, self.settings)
        self.assertEqual(tags, {"ISPIN": "2"})
        self.assertEqual(note, "自旋设置: 含磁性元素（pM、fE），已设 ISPIN=2")

    def test_zero_magmom_element_uses_nonmagnetic_ispin1(self):
        put(self.poscar, FE4O6.replace("Fe O\n4 6\n", "Ru O\n4 6\n"))
        cfg = self.settings["magnetism"]
        cfg["magnetic_elements"] = cfg["magnetic_elements"] + ",Ru"
        tags, note = prep.magnetism_overrides(self.poscar, self.settings)
        self.assertEqual(tags, {"ISPIN": "1"})
        self.assertEqual(note, "自旋设置: 无磁性元素，已设 ISPIN=1")

        mixed = FE4O6.replace("Fe O\n4 6\n", "Fe Ru O\n4 4 2\n")
        put(self.poscar, mixed)
        tags, note = prep.magnetism_overrides(self.poscar, self.settings)
        self.assertEqual(tags, {"ISPIN": "2", "MAGMOM": "4*4 4*0 2*0"})
        self.assertEqual(note, "自旋设置: 含磁性元素（Fe），已设 ISPIN=2, MAGMOM=4*4 4*0 2*0")

        default_magnetic = {e.strip().lower() for e in config.DEFAULTS["magnetism"]["magnetic_elements"].split(",")}
        self.assertNotIn("ru", default_magnetic)

    def test_neb_spin_uses_first_image_or_initial_endpoint(self):
        self.settings["vasp_gen"]["incar_overrides"] = "IMAGES=3; SPRING=-7; LCLIMB=.FALSE."
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        put(self.poscar, CU8O2)
        image = self.work / "00/POSCAR"
        image.parent.mkdir()
        put(image, FE4O6)
        initial = put(self.work / "ini", CU8O2)

        for has_image in (True, False):
            with self.subTest(has_image=has_image):
                if not has_image:
                    image.unlink()
                    put(initial, FE4O6)
                summary = prep.prepare_vasp_directory(self.work, "neb", self.settings, ntasks=28,
                                                      neb_images=2, force=not has_image)
                tags = incar.load(self.work / "INCAR")
                keys = ("ISPIN", "MAGMOM", "IMAGES", "SPRING", "LCLIMB")
                self.assertEqual([tags[key] for key in keys], ["2", "4*4 6*0", "2", "-5", ".TRUE."])
                self.assertIn("自旋设置: 含磁性元素（Fe），已设 ISPIN=2, MAGMOM=4*4 6*0", summary.notes)

    def endpoints(self, initial="POSCAR_IS", final="POSCAR_FS"):
        paths = tuple(self.work / name for name in (initial, final))
        for path, label in zip(paths, ("initial", "final")):
            path.parent.mkdir(parents=True, exist_ok=True)
            put(path, label + "\n")
        return paths

    def image_poscars(self, *structures):
        paths = []
        for index, structure in enumerate(structures):
            path = self.work / "{:02d}/POSCAR".format(index)
            path.parent.mkdir(exist_ok=True)
            paths.append(put(path, structure))
        return paths

    def test_write_neb_movie_positive_scale_direct_frames_and_species_order(self):
        structure = ("Skew cell\n2\n1 2 0\n0 3 4\n0 0 5\nFe O\n2 1\nSelective dynamics\nDirect\n"
                     "0.5 0.25 0.125 T F F\n0 0 0 F F F\n0 0 0.25 T T T\n")
        paths = self.image_poscars(structure, structure.replace("0 0 0.25", "0 0 0.5"))
        movie = self.work / "movie.xyz"
        self.assertEqual(prep.write_neb_movie(self.work, paths), movie)
        header = 'Lattice="2 4 0 0 6 8 0 0 10" Properties=species:S:1:pos:R:3 image='
        self.assertEqual(movie.read_bytes(), (
            "3\n" + header + "00\n"
            "Fe 1.00000000 3.50000000 3.25000000\nFe 0.00000000 0.00000000 0.00000000\n"
            "O 0.00000000 0.00000000 2.50000000\n"
            "3\n" + header + "01\n"
            "Fe 1.00000000 3.50000000 3.25000000\nFe 0.00000000 0.00000000 0.00000000\n"
            "O 0.00000000 0.00000000 5.00000000\n"
        ).encode())

    def test_write_neb_movie_negative_volume_scales_cartesian_positions(self):
        paths = self.image_poscars("Skew cell\n-120\n1 2 0\n0 3 4\n0 0 -5\nFe\n1\nCartesian\n0.5 -1 1.5\n")
        movie = prep.write_neb_movie(self.work, paths)
        self.assertEqual(movie.read_bytes(), (
            '1\nLattice="2 4 0 0 6 8 0 0 -10" Properties=species:S:1:pos:R:3 image=00\n'
            "Fe 1.00000000 -2.00000000 3.00000000\n"
        ).encode())

    def test_write_neb_movie_three_component_scale_for_both_coordinate_modes(self):
        structure = "Skew cell\n2 3 4\n1 2 0\n0 3 4\n0 0 -5\nFe\n1\nDirect\n0.5 -1 1.5\n"
        paths = self.image_poscars(structure, structure.replace("Direct", "Cartesian"))
        movie = prep.write_neb_movie(self.work, paths)
        header = 'Lattice="2 6 0 0 9 16 0 0 -20" Properties=species:S:1:pos:R:3 image='
        self.assertEqual(movie.read_bytes(), (
            "1\n" + header + "00\nFe 1.00000000 -6.00000000 -46.00000000\n"
            "1\n" + header + "01\nFe 1.00000000 -3.00000000 6.00000000\n"
        ).encode())

    def test_write_neb_movie_skips_vasp4_and_mismatched_frames(self):
        for structure, reason in (
            (POSCAR.replace("Fe O\n", ""), "is VASP 4 (no species line)"),
            (POSCAR.replace("Fe O", "O Fe"), "has different species or atom counts"),
            (POSCAR.replace("1.0\n", "2.0\n"), "has different lattice vectors"),
        ):
            with self.subTest(reason=reason):
                paths = self.image_poscars(POSCAR, structure)
                notes = []
                self.assertIsNone(prep.write_neb_movie(self.work, paths, notes=notes))
                self.assertEqual(notes, ["movie.xyz skipped: 01/POSCAR " + reason])
                self.assertFalse((self.work / "movie.xyz").exists())

    def test_prepared_neb_movie_uses_fixed_images_and_both_endpoints(self):
        self.settings["kpoints"]["enabled"] = "no"
        self.settings["potcar"]["enabled"] = "no"
        endpoint = POSCAR.replace("0.5 0.5 0.5", "0.75 0.75 0.75")
        paths = self.image_poscars(POSCAR, POSCAR, endpoint)

        def fix_image(directory, settings, *, poscar_path, calc_type, notes):
            self.assertEqual(poscar_path, paths[1])
            return put(poscar_path, FIXED.replace("0.5 0.5 0.5", "0.25 0.25 0.25"))

        with patch.object(prep, "fix_atoms", side_effect=fix_image):
            result = prep.prepare_vasp_directory(self.work, "neb", self.settings, ntasks=28, neb_images=1)
        movie = self.work / "movie.xyz"
        poscar_movie = self.work / "movie"
        self.assertIn(movie, result.created)
        self.assertIn(poscar_movie, result.created)
        self.assertEqual(result.fixed, [paths[1]])
        expected_poscar_movie = b"".join(path.read_bytes().replace(b"\r\n", b"\n") for path in paths)
        self.assertEqual(poscar_movie.read_bytes(), expected_poscar_movie)
        self.assertNotIn(b"\r", poscar_movie.read_bytes())
        atoms = [line for line in movie.read_text(encoding="utf-8").splitlines() if line.startswith("O ")]
        self.assertEqual(atoms, ["O 1.50000000 1.50000000 1.50000000", "O 0.75000000 0.75000000 0.75000000",
                                 "O 2.25000000 2.25000000 2.25000000"])

    def test_write_neb_poscar_movie_normalizes_crlf_and_respects_overwrite(self):
        crlf_paths = []
        for idx, frame in enumerate((POSCAR, FIXED)):
            p = self.work / "{:02d}/POSCAR".format(idx)
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(frame.rstrip("\n").replace("\n", "\r\n").encode("utf-8"))
            crlf_paths.append(p)
        out = prep.write_neb_poscar_movie(self.work, crlf_paths)
        self.assertEqual(out, self.work / "movie")
        self.assertEqual(out.read_bytes(), (POSCAR + FIXED).encode("utf-8"))

        notes = []
        self.assertIsNone(prep.write_neb_poscar_movie(self.work, crlf_paths, notes=notes, overwrite=False))
        self.assertTrue(any(note.startswith("movie skipped:") for note in notes))

    def mock_neb(self, method, initial, final, count, *, stdin=""):
        args = [str(initial), str(final), str(count)] if method == "nebmake" else []
        script = """import sys
from pathlib import Path
assert sys.argv[1:] == {!r}
assert sys.stdin.buffer.read() == {!r}
assert Path({!r}).read_bytes() == b'initial\\n'
assert Path({!r}).read_bytes() == b'final\\n'
assert Path.cwd() == Path({!r})
for index in range({}):
    folder = Path('{{:02d}}'.format(index))
    folder.mkdir(exist_ok=True)
    (folder / 'POSCAR').write_bytes({!r}.replace(b'Iron oxide', b'generated image %d' % index))
""".format(args, stdin.encode("utf-8"), str(initial), str(final), str(self.work), count + 2,
           POSCAR.rstrip().replace("\n", "\r\n").encode())
        self.settings["tools"][method] = self.mock_command("mock {}.py".format(method), script)

    def assert_images(self, result, count):
        expected = [self.work / "{:02d}/POSCAR".format(index) for index in range(count + 2)]
        movie = self.work / "movie.xyz"
        poscar_movie = self.work / "movie"
        self.assertEqual(result.images, expected)
        self.assertEqual(result.created, expected + [self.work / "INCAR", movie, poscar_movie])
        for index, path in enumerate(expected):
            self.assertEqual(path.read_bytes(), POSCAR.replace("Iron oxide", "generated image {}".format(index)).encode())
        self.assertEqual(poscar_movie.read_bytes(), b"".join(path.read_bytes() for path in expected))
        headers = movie.read_text(encoding="utf-8").splitlines()[1::4]
        self.assertEqual([line.rsplit("image=", 1)[-1] for line in headers], [path.parent.name for path in expected])

    def test_vaspkit_505_standard_stdin_and_sync_incar(self):
        self.endpoints("IS/POSCAR", "FS/POSCAR")
        self.mock_neb("vaspkit", "IS/POSCAR", "FS/POSCAR", 4, stdin="505\nIS/POSCAR FS/POSCAR 4\n")
        result = prep.generate_neb_images(self.work, self.settings)
        self.assert_images(result, 4)
        tags = incar.load(self.work / "INCAR")
        self.assertEqual([tags[key] for key in ("IMAGES", "SPRING", "LCLIMB")], ["4", "-5", ".TRUE."])
        self.assertEqual(prep.generate_neb_images(self.work, self.settings), prep.Preparation())

    def test_vaspkit_505_stages_endpoints_with_spaces_or_outside_job(self):
        directory = self.work / "NEB job"
        directory.mkdir()
        initial = directory / "start file.vasp"
        initial.write_bytes(b"initial\r\n")
        final = self.work / "POSCAR"
        final.write_bytes(b"final")
        self.settings["neb"].update(initial_poscar=initial.name, final_poscar=str(final))
        self.mock_vaspkit(r"""import sys
from pathlib import Path

task, prompt, end = sys.stdin.buffer.read().decode().split('\n')
assert task == '505' and end == '' and '"' not in prompt
ini, fin, images = prompt.split()
scratch, filename = ini.split('/')
assert scratch.startswith('.vaspkit-') and filename == 'ini.vasp'
assert fin == scratch + '/fin.vasp'
start = Path(ini).read_bytes()
finish = Path(fin).read_bytes()
assert start == b'initial\n' and finish == b'final\n'
assert images == '2'
for index in range(4):
    path = Path('{:02d}'.format(index))
    path.mkdir()
    (path / 'POSCAR').write_bytes(finish if index == 3 else start)
""")
        result = prep.generate_neb_images(directory, self.settings, images=2)
        self.assertEqual(len(result.images), 4)
        self.assertTrue(any(note.startswith("movie.xyz skipped: 00/POSCAR") for note in result.notes))
        self.assertFalse((directory / "movie.xyz").exists())
        self.assertEqual((directory / "00/POSCAR").read_bytes(), b"initial\n")
        self.assertEqual((directory / "03/POSCAR").read_bytes(), b"final\n")
        self.assertEqual(list(directory.glob(".vaspkit-*")), [])
        self.assertEqual(initial.read_bytes(), b"initial\r\n")
        self.assertEqual(final.read_bytes(), b"final")

    def test_custom_vaspkit_501_stdin_and_forced_regeneration(self):
        initial, final = self.endpoints("initial/POSCAR", "final/POSCAR")
        self.settings["neb"].update(custom_stdin="501; {initial}; {final}; {images}", spring="-3", lclimb="no")
        directory = self.work / "01"
        directory.mkdir()
        image = put(directory / "POSCAR", "old image\n")
        put(self.work / "INCAR", "ENCUT=520; IMAGES=4; SPRING=-5\n")
        self.mock_neb("vaspkit", initial, final, 2, stdin="501\n{}\n{}\n2\n".format(initial, final))
        self.assertEqual(prep.generate_neb_images(self.work, self.settings), prep.Preparation())
        self.assertEqual(image.read_bytes(), b"old image\n")
        result = prep.generate_neb_images(self.work, self.settings, images=2, force=True)
        self.assert_images(result, 2)
        tags = incar.load(self.work / "INCAR")
        self.assertEqual([tags[key] for key in ("IMAGES", "SPRING", "LCLIMB", "ENCUT")],
                         ["2", "-3", ".FALSE.", "520"])

    def test_nebmake_uses_configured_endpoints_and_updates_incar(self):
        initial, final = self.endpoints("start file", "finish file")
        self.settings["neb"].update(method="nebmake", initial_poscar=initial.name, final_poscar=final.name,
                                    images="2", custom_stdin="501; unused")
        self.mock_neb("nebmake", initial, final, 2)
        result = prep.generate_neb_images(self.work, self.settings)
        self.assert_images(result, 2)
        self.assertEqual(incar.load(self.work / "INCAR")["IMAGES"], "2")

    def test_endpoint_priority_and_nebmake_accepts_converted_cif(self):
        self.endpoints()
        final = put(self.work / "FiN", "final\n")
        initial = put(self.work / "InI.CiF", "opaque CIF\n")
        self.assertEqual(prep.neb_endpoints(self.work, self.settings), (initial, final))
        preferred = put(self.work / "ini.vasp", "preferred\n")
        self.assertEqual(prep.neb_endpoints(self.work, self.settings), (preferred, final))
        preferred.unlink()
        self.mock_vaspkit(r"""import sys
from pathlib import Path
assert sys.stdin.buffer.read() == b'105\nstructure.cif\n\n'
Path('POSCAR').write_bytes(b'initial\r\n')
""")
        self.settings["neb"]["method"] = "nebmake"
        self.settings["tools"]["nebmake"] = self.mock_command("mock nebmake.py", r"""import sys
from pathlib import Path
initial, final, count = sys.argv[1:]
assert Path(initial).suffix == '.vasp'
assert Path(initial).read_bytes() == b'initial\n'
assert Path(final).name == 'FiN'
for index in range(int(count) + 2):
    path = Path('{{:02d}}'.format(index))
    path.mkdir()
    (path / 'POSCAR').write_bytes({!r}.replace(b'Iron oxide', b'generated image %d' % index))
""".format(POSCAR.encode()))
        self.assert_images(prep.generate_neb_images(self.work, self.settings, images=2), 2)
        self.assertFalse((self.work / "ini.vasp").exists())
        self.assertEqual(list(self.work.glob(".vaspkit-*")), [])

    def test_prefixed_and_bare_is_fs_endpoints_and_priority(self):
        ru_dir = self.work / "ru_prefixed"
        ru_dir.mkdir()
        put(ru_dir / "this.vasp", "ignore\n")
        put(ru_dir / "analysis.vasp", "ignore\n")
        put(ru_dir / "POSCAR", "ignore\n")
        put(ru_dir / "IS_to_FS.vasp", "ignore\n")
        put(ru_dir / "Ru_100_IS.out", "ignore\n")
        ru_is = put(ru_dir / "Ru_100_IS.vasp", "initial\n")
        ru_fs = put(ru_dir / "Ru_100_FS.vasp", "final\n")
        self.assertEqual(prep.neb_endpoints(ru_dir, self.settings), (ru_is, ru_fs))

        # Exact POSCAR_IS and ini.vasp keep higher priority over prefixed matches.
        poscar_is = put(ru_dir / "POSCAR_IS", "exact\n")
        self.assertEqual(prep.neb_endpoints(ru_dir, self.settings), (poscar_is, ru_fs))
        ini_vasp = put(ru_dir / "ini.vasp", "preferred\n")
        self.assertEqual(prep.neb_endpoints(ru_dir, self.settings), (ini_vasp, ru_fs))

        # .vasp preferred over .cif when both match.
        cif_is = put(ru_dir / "Ru_100_IS.cif", "cif\n")
        ini_vasp.unlink()
        poscar_is.unlink()
        self.assertEqual(prep.neb_endpoints(ru_dir, self.settings), (ru_is, ru_fs))
        self.assertNotEqual(prep.neb_endpoints(ru_dir, self.settings)[0], cif_is)

        # Bare IS.vasp / FS.vasp, prefix IS_Ru_100.cif / FS_Ru_100.cif, and extensionless names.
        for name, i_file, f_file in (
            ("bare", "IS.vasp", "FS.vasp"),
            ("cif_prefixed", "IS_Ru_100.cif", "FS_Ru_100.cif"),
            ("no_ext", "Ru_100_IS", "Ru_100_FS"),
        ):
            with self.subTest(name=name):
                sub = self.work / name
                sub.mkdir()
                expected = (put(sub / i_file, "i\n"), put(sub / f_file, "f\n"))
                self.assertEqual(prep.neb_endpoints(sub, self.settings), expected)

        # Ambiguous multiple initial endpoints raise ValueError.
        amb = self.work / "ambiguous"
        amb.mkdir()
        put(amb / "A_IS.vasp", "a\n")
        put(amb / "B_IS.vasp", "b\n")
        put(amb / "A_FS.vasp", "f\n")
        with self.assertRaisesRegex(ValueError, "多个 NEB 初态结构文件"):
            prep.neb_endpoints(amb, self.settings)

    def test_missing_endpoint_skips_and_partial_tool_output_can_be_retried(self):
        self.assertEqual(prep.generate_neb_images(self.work, self.settings), prep.Preparation())
        self.endpoints()
        self.mock_vaspkit("""from pathlib import Path
Path('01').mkdir()
Path('01/POSCAR').write_bytes(b'incomplete image\\n')
""")
        with self.assertRaisesRegex(ValueError, "did not write .*00"):
            prep.generate_neb_images(self.work, self.settings)
        self.assertFalse((self.work / "01/POSCAR").exists())
        self.assertFalse((self.work / "INCAR").exists())

    def test_failed_forced_interpolation_restores_existing_images(self):
        self.endpoints()
        folder = self.work / "01"
        folder.mkdir()
        image = put(folder / "POSCAR", "old image\n")
        self.mock_vaspkit(r"""from pathlib import Path
Path('00').mkdir()
Path('00/POSCAR').write_bytes(b'new image\n')
Path('01/POSCAR').write_bytes(b'changed image\n')
raise SystemExit(7)
""")
        with self.assertRaisesRegex(ValueError, "exited with status 7"):
            prep.generate_neb_images(self.work, self.settings, force=True)
        self.assertEqual(image.read_bytes(), b"old image\n")
        self.assertFalse((self.work / "00/POSCAR").exists())

    def test_missing_vaspkit_keeps_incar_and_creates_no_non_incar_inputs(self):
        put(self.poscar, POSCAR)
        with self.assertRaisesRegex(ValueError, "VASPKIT unavailable"):
            prep.fix_atoms(self.work, self.settings)
        summary = prep.prepare_vasp_directory(self.work, "opt", self.settings, ntasks=28)
        for prefix in ("KPOINTS skipped: VASPKIT unavailable (", "POTCAR skipped: VASPKIT unavailable (",
                       "Atom fixing failed for POSCAR: VASPKIT unavailable ("):
            self.assertTrue(any(note.startswith(prefix) for note in summary.notes), summary.notes)
        self.assertEqual(summary.created, [self.work / "INCAR"])
        self.assertEqual(self.poscar.read_bytes(), POSCAR.encode())
        self.assertEqual({path.name for path in self.work.iterdir()}, {"INCAR", "POSCAR"})

        self.endpoints()
        with self.assertRaisesRegex(ValueError, "VASPKIT unavailable"):
            prep.generate_neb_images(self.work, self.settings)
        self.settings["vasp_gen"]["incar_overrides"] = "ENCUT=510; IMAGES=6"
        for method, name in (("vaspkit", "VASPKIT"), ("nebmake", "nebmake.pl")):
            with self.subTest(method=method):
                self.settings["neb"]["method"] = method
                summary = prep.prepare_vasp_directory(self.work, "neb", self.settings, ntasks=28,
                                                      force=True, neb_images=2)
                self.assertEqual(summary.created, [self.work / "INCAR"])
                self.assertTrue(any(note.startswith("NEB interpolation failed: {} unavailable (".format(name))
                                    for note in summary.notes), summary.notes)
                tags = incar.load(self.work / "INCAR")
                self.assertEqual([tags[key] for key in ("IMAGES", "SPRING", "LCLIMB", "ENCUT")],
                                 ["2", "-5", ".TRUE.", "510"])
                self.assertEqual({path.name for path in self.work.iterdir()},
                                 {"INCAR", "POSCAR", "POSCAR_IS", "POSCAR_FS"})
