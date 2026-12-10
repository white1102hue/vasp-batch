import configparser
import os
from pathlib import Path
from unittest.mock import patch

from support import ROOT, WorkspaceTest, put
from vasp_batch import config, incar


class IncarTests(WorkspaceTest):
    def test_comments_and_multiple_tags(self):
        original = "## header\n ncore  = 14  ; ENCUT=450 ! old  values\n# NSW = 5\nSYSTEM = \"Fe; O#1\"\n"
        self.assertEqual(incar.parse(original), {"NCORE": "14", "ENCUT": "450", "SYSTEM": '"Fe; O#1"'})
        updated = incar.update(original, {"NCORE": "7", "ENCUT": "500.25", "NSW": "0"})
        self.assertEqual(updated, original.replace("14", "7").replace("450", "500.25") + "NSW = 0\n")

    def test_case_insensitive_override_and_validation(self):
        self.assertEqual(incar.parse_overrides(["ncore=7", "NSW = 0"]), {"NCORE": "7", "NSW": "0"})
        for invalid in ("NSW", "NSW=", "NSW=10;NCORE=5", "TAG=value\nsecond"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                incar.parse_overrides([invalid])

    def test_ncore_adaptation_and_override(self):
        directory = self.work / "a"
        notes = incar.apply(directory, "neb", ntasks=16)
        self.assertEqual(incar.load(directory / "INCAR")["NCORE"], "4")
        self.assertIn("Adjusted NCORE", notes[0])
        notes = incar.apply(directory, assignments=["images=3"], ntasks=28)
        self.assertTrue(any("IMAGES=3 does not divide" in warning for warning in notes))
        notes = incar.apply(directory, assignments=["images=4"], ntasks=28, ncore=3)
        self.assertEqual(incar.load(directory / "INCAR")["NCORE"], "3")
        self.assertTrue(any("NCORE=3 does not divide 7" in warning for warning in notes))
        with self.assertRaises(FileExistsError):
            incar.apply(directory, "opt")

    def test_scientific_warning_conditions(self):
        directory = self.work
        tags = incar.parse("ICHARG=11;ISMEAR=-5;POTIM=0;IBRION=2; NCORE=3; KGAMMA=.FALSE.")
        warnings = incar.validate(tags, directory, 28)
        for warning in ("CHGCAR", "Gamma-centered", "4 usable", "NCORE=3", "VTST", "KGAMMA"):
            self.assertTrue(any(warning in value for value in warnings), warning)
        put(directory / "CHGCAR", "density\n")
        self.assertFalse(any("CHGCAR" in value for value in incar.validate(tags, directory)))

    def test_kpar_divisibility(self):
        ranks, issue = incar.task_layout({"IMAGES": "4", "KPAR": "2"}, 32)
        self.assertEqual((ranks, issue), (4, None))
        self.assertIn("KPAR=3", incar.task_layout({"IMAGES": "4", "KPAR": "3"}, 32)[1])

    def test_cli_templates_and_in_place_apply(self):
        result = self.cli("init", "site", "--type", "single", "--set", "encut=520", "NSW=0")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("incar", "apply", "site", "--set", "system=My system")
        self.assertEqual(result.returncode, 0, result.stderr)
        tags = incar.load(self.work / "site" / "INCAR")
        self.assertEqual((tags["ENCUT"], tags["SYSTEM"]), ("520", "My system"))
        self.assertEqual(self.cli("incar", "show", "opt").stdout, incar.read_template("opt"))


class ConfigTests(WorkspaceTest):
    def test_annotated_example_matches_defaults_and_standard_ini_parser(self):
        text = config.default_config_text()
        self.assertEqual((ROOT / "config.ini.example").read_bytes(), text.encode("utf-8"))
        settings = configparser.ConfigParser()
        settings.read_string(text)
        for section, values in config.DEFAULTS.items():
            self.assertEqual(dict(settings[section]), values)
        expected_keys = {
            "tools": {"vaspkit", "nebmake"},
            "kpoints": {"enabled", "scheme", "kspacing", "dos_kspacing", "gamma_only"},
            "potcar": {"enabled"},
            "fix_atoms": {"enabled", "mode", "bottom_layers", "layer_tol", "z_min", "z_max",
                          "height_coord", "freq_mode", "freq_free_elements", "apply_types", "custom_stdin"},
            "magnetism": {"enabled", "magnetic_elements", "element_magmom", "default_magmom",
                          "nonmagnetic_magmom", "set_magmom"},
            "neb": {"images", "method", "initial_poscar", "final_poscar", "spring", "lclimb", "custom_stdin"},
            "vasp_gen": {"incar_overrides"},
        }
        for section, keys in expected_keys.items():
            self.assertEqual(set(settings[section]), keys)
        self.assertEqual(set(config.GENERATION_SECTIONS), set(expected_keys))
        self.assertEqual(len(config.CONFIG_COMMENTS["fix_atoms"]), 1 + len(expected_keys["fix_atoms"]))
        self.assertEqual(settings["kpoints"]["kspacing"], "0.035")
        self.assertEqual(settings["kpoints"]["dos_kspacing"], "0.035")
        self.assertTrue(settings["fix_atoms"].getboolean("enabled"))
        self.assertEqual(settings["fix_atoms"]["mode"], "layers")
        self.assertEqual(settings["fix_atoms"]["height_coord"], "fractional")
        self.assertEqual(settings["fix_atoms"]["freq_mode"], "elements")
        self.assertEqual(settings["fix_atoms"]["freq_free_elements"], "H,C,N,O,S")
        self.assertEqual(settings["fix_atoms"]["apply_types"], "opt,freq,dimer,neb")
        self.assertTrue(settings["magnetism"].getboolean("enabled"))
        self.assertTrue(settings["magnetism"].getboolean("set_magmom"))
        self.assertEqual(settings["magnetism"]["default_magmom"], "3")
        self.assertEqual(settings["magnetism"]["nonmagnetic_magmom"], "0")
        self.assertEqual(settings["neb"]["method"], "vaspkit")

    def test_local_config_lookup_priority_and_cli_local_initialization(self):
        home = self.work / "home"
        explicit = put(self.work / "explicit.ini", "[neb]\nimages = 3\n")
        environment = put(self.work / "environment.ini", "[neb]\nimages = 2\n")
        with patch.object(Path, "cwd", return_value=self.work), patch.object(Path, "home", return_value=home):
            with patch.dict(os.environ, {"VASP_BATCH_CONFIG": ""}):
                self.assertEqual(config.config_path(), home / ".config/vasp-batch/config.ini")
                local = put(config.local_config_path(), "[neb]\nimages = 1\n")
                self.assertEqual(config.config_path(), local)
                self.assertEqual(config.load_config()["neb"]["images"], "1")
            with patch.dict(os.environ, {"VASP_BATCH_CONFIG": str(environment)}):
                self.assertEqual(config.config_path(), environment)
                self.assertEqual(config.load_config()["neb"]["images"], "2")
                self.assertEqual(config.config_path(explicit), explicit)
                self.assertEqual(config.load_config(explicit)["neb"]["images"], "3")

        result = self.cli("--config", explicit, "config", "path", env={"VASP_BATCH_CONFIG": str(environment)})
        self.assertEqual(result.stdout.strip(), str(explicit))
        self.assertEqual(self.cli("config", "path", env={"VASP_BATCH_CONFIG": ""}).stdout.strip(), str(local))
        result = self.cli("config", "init", "--local", "--force", env={"VASP_BATCH_CONFIG": str(environment)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Wrote " + str(local))
        self.assertEqual(local.read_bytes(), config.default_config_text().encode())
        self.assertEqual(config.load_config(environment)["neb"]["images"], "2")

    def test_initialization_set_and_load(self):
        path = self.work / "config" / "config.ini"
        with patch.dict(os.environ, {"VASP_BATCH_CONFIG": str(path)}):
            self.assertEqual(config.config_path(), path)
            self.assertTrue(config.init_config())
            self.assertFalse(config.init_config())
            config.set_config("slurm", "ntasks", "16")
            settings = config.load_config()
            self.assertEqual(settings["slurm"].getint("ntasks"), 16)
            self.assertEqual(settings["slurm"]["output"], "%j.out")
            self.assertEqual(set(settings.sections()), set(config.DEFAULTS))
            self.assertEqual(list(path.parent.glob(".config.ini.*")), [path.parent / ".config.ini.lock"])
            self.assertNotIn(b"\r", path.read_bytes())
            self.assertTrue(config.init_config(force=True))
            self.assertEqual(config.load_config()["slurm"]["ntasks"], "28")

    def test_atomic_write_leaves_previous_file_on_replacement_failure(self):
        path = put(self.work / "config.ini", "original\n")
        with patch("vasp_batch.config.os.replace", side_effect=OSError("cannot replace")):
            with self.assertRaisesRegex(OSError, "cannot replace"):
                config.atomic_text(path, "changed")
        self.assertEqual(path.read_bytes(), b"original\n")
        self.assertEqual(list(self.work.iterdir()), [path])

    def test_config_override_and_bad_ini(self):
        path = self.work / "custom.ini"
        result = self.cli("config", "init", "--config", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("--config", path, "config", "set", "vasp.command=vasp_gam")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.load_config(path)["vasp"]["command"], "vasp_gam")
        self.assertFalse((self.work / "config.ini").exists())
        put(path, "not an ini file\n")
        with self.assertRaises(configparser.Error):
            config.load_config(path)
        self.assertEqual(self.cli("--config", path, "config", "show").returncode, 2)
