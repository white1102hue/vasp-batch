# vasp-batch

面向 Linux HPC 的 VASP 批处理、LOBSTER 分析和 Slurm 作业工具。运行时只需 Python 3.8+ 标准库。求解器、MPI 和 Slurm 由集群提供。命令名为 `vasp-batch`，也可使用 `vbatch`。

## 安装与卸载

```bash
bash install.sh
export PATH="$HOME/.local/bin:$PATH"
vasp-batch --version
```

默认安装无需网络或 pip，使用 `--prefix DIR` 可指定安装位置。也可运行 `bash install.sh --pip`，或在已激活的 Python 环境中执行 `python3 -m pip install .`。离线 pip 构建需要环境已安装 setuptools 61+ 和 wheel，可使用 `python3 -m pip install --no-build-isolation --no-deps .`。

安装时仅在配置缺失时写入 `~/.config/vasp-batch/config.ini`，使用 `--force-config` 可恢复默认配置。用 `bash uninstall.sh [--prefix DIR]` 卸载脚本安装的版本，附加 `--purge-config` 可删除配置。直接用 pip 安装的版本通过同一 Python 环境中的 `python3 -m pip uninstall vasp-batch` 卸载。

## VASPKIT 风格编号菜单

直接运行 `vasp-batch`、`vbatch` 或 `vasp-batch menu` 打开菜单。输入 `1`–`3` 进入子菜单，也可从任意菜单直接输入两位功能码。执行功能码对应的任务后，菜单自动退出并返回该任务的退出码。输入 `0` 返回主菜单，在主菜单输入 `0` 退出。输入 `q`、`quit` 或 `exit` 可立即退出。

```bash
vasp-batch -t 11
vbatch --task 33
```

`-t` / `--task` 执行一个任务，按提示输入参数，回车使用默认值。可用 `--config FILE` 指定集群配置。

| 菜单 | 功能码 | 操作 |
| --- | --- | --- |
| 1 生成 VASP 任务文件 | `11` | 从当前目录读取单个任务，生成 VASP 输入和 `vasp6.1.0.sh`；粗优化使用 `vasp5.4.1.sh`，NEB 和 Dimer 使用 `vtst_vasp6.1.0.sh` |
| | `12` | 从 `./Input/` 批量读取结构，在当前目录创建各任务目录和 `sub_vasp.sh` |
| 2 生成 LOBSTER 任务文件 | `21` | 在当前目录生成 `lobsterin` 和 `sub_lobster.sh` |
| | `22` | 为当前目录中含 `WAVECAR`、`POSCAR` 或 `POTCAR` 的直接子目录生成 `lobsterin`，并生成 `./sub_lobster.sh` |
| 3 结果汇总与结构提取 | `31` | 立即打印 VASP 状态表格，并写入 `./result.csv` |
| | `32` | 立即汇总 LOBSTER ICOHP 到 `./icohp_summary.csv` |
| | `33` | 立即提取已完成任务的结构到 `./CONTCARs/<子目录名>.vasp` |

`11` 和 `12` 默认选择结构优化（`1`），选择 `9`（`coarse`）进行粗优化（VASP 5.4.1），NEB 另询问中间图像数（默认 4）。粗优化的 VASP 批量脚本会传入 `--coarse`，NEB 和 Dimer 会传入 `--vtst`。`21` 和 `22` 的默认能量窗口为 `-15 5`，留空原子对使用 `cohpGenerator`。菜单自动生成提交脚本，常规 MPI 核数取 `[slurm] ntasks`（默认 28），粗优化取 `[vasp_coarse] ntasks`（默认 28），VASP 同时据此适配 `NCORE`。已有目标文件时，覆盖提示会显示文件总数和最多五个文件名，回车保留。按屏幕给出的 `sbatch` 命令提交。

`init`、`incar`、`run`、`status`、`lobster`、`script`、`config` 和 `doctor` 仍可直接通过 CLI 使用。

## VASP 输入准备

菜单 `11` 和 `12` 根据模板和配置写入 `INCAR`，并直接调用外部工具准备其余 VASP 输入。用 `[tools] vaspkit` 和 `[tools] nebmake` 配置命令或路径，默认分别为 `vaspkit` 和 `nebmake.pl`。相对工具路径以启动菜单时的当前目录为基准。所需工具不可用或执行失败时，菜单会显示提示。

- **普通单任务**从当前目录依次优先查找 `POSCAR`、唯一的 `.vasp` 文件、唯一的 `.cif` 文件。文件扩展名不区分大小写。同一优先级有多个文件时，可移入 `Input/` 批量准备。
- **普通批量任务**读取 `Input/` 的直接子项，目录名不区分大小写。例如 `Input/slab.vasp`、`Input/bulk.cif` 和 `Input/oxide/POSCAR` 分别准备到 `./slab/`、`./bulk/` 和 `./oxide/`。源结构保留。复制和转换生成的 `POSCAR` 使用 LF。
- **CIF 转换**调用 VASPKIT 任务 `105`。转换在临时目录中运行，完成后清理。 [VASPKIT 手册](https://vaspkit.com/tutorials.html#generate-poscar)

- **KPOINTS** 计算目录中已有非空 `KPOINTS` 时直接沿用，无需确认，也不会覆盖。切换计算类型或强制覆盖 `INCAR` 时同样保留。文件缺失或为空且启用生成时，由 VASPKIT 任务 `102` 生成。`[kpoints] enabled` 默认为 `yes`。`scheme = 1` 使用 Monkhorst-Pack，默认的 `scheme = 2` 使用 Gamma 中心。DOS 和 ICOHP 使用 `dos_kspacing = 0.035`，粗优化（`coarse`）使用 `coarse_kspacing = 0.06`（填 `0` 表示仅用 Gamma 点），其余计算使用 `kspacing = 0.035`，单位均为 `2π/Å`。`gamma_only = yes` 向 VASPKIT 传入间距 `0`，默认值为 `no`。INCAR 中的正值 `KSPACING` 或 `enabled = no` 会跳过生成。 [VASPKIT 手册](https://vaspkit.com/tutorials.html#generate-input-files)
- **POTCAR** 计算目录中已有非空 `POTCAR` 时直接沿用，无需确认，也不会覆盖。切换计算类型或强制覆盖 `INCAR` 时同样保留。文件缺失或为空且启用生成时，由 VASPKIT 任务 `103` 根据 POSCAR 的元素顺序和 VASPKIT 的赝势库配置生成。`[potcar] enabled` 默认为 `yes`。 [VASPKIT 功能列表](https://vaspkit.com/features.html)
- **固定原子** 默认启用（`[fix_atoms]` 下的 `enabled = yes`），适用于 `apply_types = opt,coarse,freq,dimer,neb`。

  `freq` 默认使用 `freq_mode = elements`。`freq_free_elements = H,C,N,O,S` 指定保持自由（`T T T`）的吸附物元素，其余元素的原子全部固定（`F F F`），覆盖基底的所有层。元素名可用逗号或空白分隔，不区分大小写。该模式直接重写 `POSCAR` 中的固定标记，包括先前 `opt` 留下的部分固定，无需调用 VASPKIT。设置 `freq_mode = vaspkit` 可改用任务 `402`。

  `opt`、`dimer` 和 `neb` 默认调用 VASPKIT 任务 `402` 固定底部两层，已有 `Selective dynamics` 的结构保留原有固定设置。`mode = layers` 按层固定，默认 `bottom_layers = 2`，分层容差 `layer_tol = 0.5` Å。`mode = heights` 按 `z_min` 至 `z_max` 的高度范围固定（默认 0.0 至 0.5，要求 `z_min` < `z_max`），`height_coord = fractional` 使用分数坐标，`height_coord = cartesian` 使用笛卡尔坐标（Å）。`402` 自动识别 1.3.x 和 1.4+/1.5.x 的菜单，后者按层固定时用晶格 c 矢量的长度将容差换算为分数坐标。`402` 在临时目录中运行，固定后的结构以原子方式写回 `POSCAR`，计算目录中不会留下本次生成的 `POSCAR_FIX` 或 `POSCAR_FIX.vasp`，也不会创建 `POSCAR.unfixed`。填写 `custom_stdin` 会调用 VASPKIT 并跳过菜单探测，使用分号分隔提示答复，支持 `{poscar}`、`{layer_tol}`、`{bottom_layers}`、`{z_min}` 和 `{z_max}`。 [VASPKIT 分层固定手册](https://vaspkit.com/tutorials.html#fix-atoms-by-layers)
- **自旋设置** 默认启用（`[magnetism] enabled = yes`）。POSCAR 中任一元素匹配 `magnetic_elements` 时设为 `ISPIN = 2`，并按 POSCAR 顺序写入各元素的初始磁矩，例如 `MAGMOM = 4*4 6*0`。可用 `element_magmom` 指定各元素的磁矩（μB），其余磁性元素使用 `default_magmom`，非磁性元素使用 `nonmagnetic_magmom`。`set_magmom = no` 仅自动设置 `ISPIN`。纯非磁性结构设为 `ISPIN = 1`。VASP 4 格式无元素名时保留模板中的 `ISPIN`。NEB 优先读取 `00/POSCAR`，也可使用初始端点。
- **NEB 端点** 单任务放在当前目录，批量任务放在 `Input/<任务名>/`。初始结构依次查找 `ini.vasp`、`ini.cif`、`ini`，终止结构依次查找 `fin.vasp`、`fin.cif`、`fin`，均不区分大小写。也支持 `[neb] initial_poscar` 和 `final_poscar` 指定的备用路径，以及 `POSCAR_IS` / `POSCAR_FS`、`IS/POSCAR` / `FS/POSCAR` 和 `initial/POSCAR` / `final/POSCAR`。例如 `Input/migration/ini.cif` 和 `Input/migration/fin.vasp` 会生成 `./migration/ini.vasp` 和 `./migration/fin.vasp` 后插点。
- **NEB 插点** 默认调用 VASPKIT 线性插值任务 `505`，也可设置 `[neb] method = nebmake` 使用 `nebmake.pl`。CIF 端点先转换为 `.vasp`。两端应有相同的晶胞、元素顺序和原子数。默认生成 `00/POSCAR` 至 `05/POSCAR`，其中 `01` 至 `04` 为中间图像。`spring = -5` 和 `lclimb = .TRUE.` 随图像数写入 INCAR。已有图像可在确认覆盖后重新插点。启用固定原子时只处理需要固定的中间图像，`00/POSCAR` 用于准备 KPOINTS 和 POTCAR。 [VASPKIT 功能列表](https://vaspkit.com/features.html)
- **NEB 可视化** 准备任务时，完成中间图像的原子固定后，按顺序读取 `00/POSCAR` 至 `NN/POSCAR`，生成扩展 XYZ 轨迹 `movie.xyz`，可用 ASE 或 OVITO 快速查看反应路径。默认包含两个端点和四个中间图像，共六帧。图像缺失、晶胞、元素顺序或原子数不一致，或使用缺少元素名的 VASP 4 格式时，会提示跳过轨迹生成。 [ASE 轨迹读取](https://docs.ase-lib.org/howtos_generated/howto_io/io_file_conversion.html) [OVITO XYZ 格式](https://www.ovito.org/manual/reference/file_formats/input/xyz.html)
- **NEB 自定义输入** `[neb] custom_stdin` 接受分号分隔的 VASPKIT 提示答复，并替换 `{initial}`、`{final}` 和 `{images}`。例如 `505; {initial} {final} {images}`（两端路径均不含空白字符）。本地定制版本若将插值编号设为 `501`，可在此填写该版本的任务号和提示答复。 [VASPKIT 功能列表](https://vaspkit.com/features.html)

`[vasp_gen] incar_overrides` 接受分号分隔的 INCAR 项，例如 `ENCUT=520; EDIFF=1E-6`。这里显式指定的 `ISPIN` 和 `MAGMOM` 优先于自动自旋设置。NEB 的 `IMAGES`、`SPRING` 和 `LCLIMB` 以 `[neb]` 和菜单选择为准。

## 进阶 CLI · VASP

```bash
vasp-batch incar list
vasp-batch init calc_a calc_b --type opt --ntasks 28 --set ENCUT=500
vasp-batch incar check calc_a calc_b --ntasks 28
vasp-batch run --dry-run
vasp-batch script submit vasp-batch --ntasks 28
vasp-batch status --csv status.csv
vasp-batch extract
vasp-batch extract calc_a calc_b --output structures
```

普通目录需要 `POSCAR`、`INCAR`、`POTCAR`，并提供 `KPOINTS` 或在 INCAR 设置正值 `KSPACING`。NEB 使用 `IMAGES` 指定中间图像数。例如 `IMAGES=4` 时应提供 `00/POSCAR` 至 `05/POSCAR`，MPI 进程数须能被 4 整除。每张中间图像的电子收敛均参与判定，批处理 CSV 中的 NEB 能量为中间图像最高的 `energy(sigma->0)`。

`incar show TYPE` 查看模板，`incar apply DIR --set KEY=VALUE` 更新现有 INCAR。应用模板覆盖已有 INCAR 时使用 `--force`。给定 `--ntasks` 后，自动调整模板中的 NCORE，显式指定的 NCORE 会原样保留并检查整除关系。

`run` 默认要求 Slurm，交互终端可以显式使用 `--local` 或 `ALLOW_LOCAL=1`。单进程且无 MPI 启动器时可以配置 `MPI_CMD=direct`。使用 `--binary vasp_gam` 或 `--binary vasp_ncl` 选取程序，`--coarse` 加载 `[vasp_coarse]` 的 VASP 5.4.1 环境（`openmpi/1.8.8-intel2015u3`、`/apps/vasp/5.4.1`、`nodefile.$SLURM_JOB_ID`），`--vtst` 加载 VTST 环境。默认跳过已收敛作业，`--force` 可重算，`--fail-fast` 可遇错停止，`--result CSV` 可改用其他结果文件。

重跑时会备份原 POSCAR，验证 CONTCAR 后才用于继续计算。静态和频率计算默认保留初始结构，如需用验证过的 CONTCAR 续算，使用 `--force-restart` 或 `FORCE_CONTCAR_RESTART=1`。NEB 默认仅重启中间图像，`--restart-endpoints` 启用端点重启。旧输出会归档，新的 `result.csv` 与完成时间以原子方式写入。作业状态包括 `FINISHED`、`UNCONVERGED` 和 `FAILED`，计算失败或未收敛时退出码默认非零。

`extract` 默认检查当前目录的直接任务子目录，也接受指定的计算目录或父目录。只有 `OUTCAR` 判定为 `FINISHED` 且 `CONTCAR` 结构有效的普通任务才会写入 `./CONTCARs/<子目录名>.vasp`。命令报告提取数量、保存目录和跳过原因，包括 NEB、未完成以及缺失或无效的结构。导出的文件使用 LF，并以原子方式写入。

## LOBSTER 与其他求解器

```bash
vasp-batch lobster init calc_a --pair 1-2 --start-energy -15 --end-energy 5
vasp-batch script submit lobster --cpus-per-task 4
vasp-batch lobster summary --csv icohp_summary.csv
vasp-batch script generate vasp-vtst --output vtst.sh --ntasks 28
vasp-batch script submit cp2k --input input.inp --dry-run
```

`lobster init` 识别 POTCAR 或 POSCAR 中的元素，可设置能量窗口、基组、展宽与积分原子对。未指定原子对时默认使用 `cohpGenerator`。运行需要非空 WAVECAR，按 LOBSTER 的 `finished in` 结束标记确认完成。各自旋通道的绝对电荷溢出单独报告，高于 5% 时提示。ICOHP 汇总包含键对、周期平移、距离、各自旋积分值和总值。

`script list` 列出十种求解器（含 `vasp-coarse`）。生成脚本可覆盖节点数、进程数、每进程 CPU 数、分区、作业名、时限和输入。`--output` 指生成的脚本路径，`--stdout` 和 `--stderr` 指 Slurm 日志模式。批处理 VASP 与 LOBSTER 脚本需要计算节点能找到已安装的 `vasp-batch`，也可将 `VASP_BATCH_SOURCE` 指向共享文件系统上的仓库 `src` 目录。

原 `script/` 启动器修复了提交目录、输入检查、MPI 参数引用和退出码传播。CP2K 限制 OpenMP 线程并保留收敛摘要。Gaussian 优先寻找 g16，回退到 g09，并在退出时清理独立的 scratch。GROMACS 支持输入前缀，LAMMPS 在 Conda 初始化时临时关闭 nounset，RASPA 检查安装数据目录。

## 配置与诊断

```bash
vasp-batch config path
vasp-batch config show
vasp-batch config set vasp.bin_dir /cluster/vasp/bin
vasp-batch --config ./cluster.ini config init
vasp-batch config init --local
vasp-batch doctor . --ntasks 28
```

配置优先级为 `--config FILE`、`VASP_BATCH_CONFIG`、当前目录的 `./vasp-batch.ini`、`~/.config/vasp-batch/config.ini`。用 `config init --local` 在项目目录生成带中文注释的配置，也可复制仓库中的 `config.ini.example` 为 `vasp-batch.ini`。用 `config path` 和 `config show` 查看当前路径和生效的设置。缺少的配置项沿用内置默认值。 [配置示例](config.ini.example)

配置保留原集群的路径和模块，支持按求解器修改。粗优化环境通过 `[vasp_coarse]` 配置（默认 `partition = n28-5120`、`ntasks = 28`、`modules = openmpi/1.8.8-intel2015u3`、`bin_dir = /apps/vasp/5.4.1`、`output = %J.stdout`、`error = %J.stderr`、`use_machinefile = yes`）。VASP 运行时可用 `INTEL_SETVARS`、`VASP_BIN_DIR`、`VASP_MODULES`、`VASP_CMD`、`MPI_CMD`、`SKIP_DIRS`、`COARSE_MODE` 和 `VTST_MODE` 覆盖环境。可将 setup 路径或模块列表设为空以停用相应初始化。LOBSTER 使用 `LOBSTER_CMD`，Gaussian 使用 `GAUSS_BIN` 和 `GAUSS_ROOT`。

`doctor` 检查 LF、shebang、输入文件、CONTCAR 和 INCAR 设置。缺少集群软件、VASPKIT 或 `nebmake.pl` 时会列出 `[INFO]`。如果只想检查源代码或运行测试，可用 `PYTHONPATH=src python3 -m unittest discover -s tests -v`。
