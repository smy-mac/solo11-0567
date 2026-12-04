# 双轮滚台：轮轨粘滑与吸收热账

这是用合成轨道轮对和固定滚轮讲解离散机械及热能收支的离线实验。需要 Python 3.11+，使用标准库和 SQLite。所有参数和阈值都是虚构教学数据。

## 从空库开始

在仓库根目录运行以下命令。`-B` 保持源目录无字节码缓存。所有运行文件放在临时目录。

```sh
work_dir=$(mktemp -d)
db="$work_dir/bench.sqlite"
python3 -B -m rollbench --db "$db" init --fixture fixtures/alpha-failure-seed.json
python3 -B -m rollbench --db "$db" step --scenario alpha-failure --event fixtures/alpha-failure-work.json
python3 -B -m rollbench --db "$db" inspect --scenario alpha-failure
python3 -B -m rollbench --db "$db" audit --scenario alpha-failure

for bench in contact absorb thermal; do
  for variant in normal failure; do
    sid="$bench-$variant"
    python3 -B -m rollbench --db "$db" init --fixture "fixtures/$sid-seed.json"
    python3 -B -m rollbench --db "$db" "$bench" --scenario "$sid" --event "fixtures/$sid-work.json"
    python3 -B -m rollbench --db "$db" inspect --scenario "$sid"
  done
done

python3 -B -m rollbench --db "$db" demo > "$work_dir/demo.json"
python3 -B -m rollbench --db "$db" demo > "$work_dir/demo-again.json"
cmp "$work_dir/demo.json" "$work_dir/demo-again.json"
python3 -B -m unittest discover -s tests -v
```

演示校验甲（低法向力）、乙（母线过压）、丙（盘热及失冷）的正常和故障分支，推进闭锁、保持、复归、重测，并审计全部 12 个场景。每个分支使用固定场景与事件键。提交前注入异常、重开库、并发以及账页篡改用基线测试验证。

## 输入与状态

种子包括 `id,kind,mode,rule_version` 和适用的初值。`kind` 为 `rail_wheel`，规则版本为 `1`。模式与提交命令一致。种子中的 `w,r` 取 0–20，`E` 取 0–3，`Tm,Td` 取 20–41，均为整数。

事件公共字段为 `key,expected_version,expected_tick,op`。场景 ID 和事件键允许 1–64 个 ASCII 字母、数字、下划线或连字符。版本和拍号由 `inspect` 的 `head` 读取，新场景从 0 开始。以下为各操作的附加字段。

| 模式 | 初值 | `work` | `hold` | `reset` |
| --- | --- | --- | --- | --- |
| `contact` | `w,r` | `v,z,N,load_source` | 无 | `lock_generation,N,load_source` |
| `absorb` | `E` | `r,A,S` | `S` | `lock_generation` |
| `thermal` | `Tm,Td` | `w,T,B,cool` | `cool` | `lock_generation` |
| `step` | `w,r,E,Tm,Td` | `T,B,A,N,S,cool,load_source` | `S,cool` | `lock_generation,N,load_source` |

外部试算或期初速度取 0–20，`T,B,A` 取 0–4，`N,S` 取 0–8。`cool` 是 JSON 布尔值。`load_source` 可识别 `rig` 与 `tire`，推进只允许 `rig`。例如，甲分支首拍提交闭锁后，以下两个事件可以依次交给 `step --scenario alpha-failure --event 文件路径`。这些命令应在演示填充恢复事件之前运行，或在单独的空库中接续甲分支首拍运行。

```json
{"key":"hold-1","op":"hold","expected_version":1,"expected_tick":1,"S":5,"cool":true}
```

```json
{"key":"reset","op":"reset","expected_version":2,"expected_tick":2,"lock_generation":1,"N":8,"load_source":"rig"}
```

`READY` 允许工作。合法故障拍照常提交并返回 `LOCKED`，锁代加一，当前试次暂时关闭。保持拍沿用原锁因，联合和接触台的第一次保持拍将双轴动能计入隔离卸能汇。复归需已有本代提交的保持拍，按台架检查停稳、恢复法向力、母线余额为零、双温均不高于 22 °C 且最近保持拍冷却开启。复归使试次加一、清除当前锁因，保持原拍号及锁代。随后以新键和当前版本提交重测。独立台只结算自己的条件、状态和账页。

## 单位、分步与核账

1 秒一拍，半径 1 m，轮对及滚轮惯量各为 1 kg·m²，同向前转为正。速度用 rad/s，转矩用 N·m，法向力用 N，能量用 J，温度用 °C。每个热体热容 1 J/K，环境 20 °C。采用 `Fraction`，约分为整数或 `p/q` 字符串。动能 `K(s)=s²/2`，热储能 `H(Θ)=Θ−20`。

1. 准入后先按期初电机温度限牵引。`Tm≥30` 上限 2，否则 4。计算 `u=w+t`、`Wm=K(u)−K(w)`、`Gm=Wm/4`，外部输入 `Wm+Gm`。
2. 按期初盘温限制动。`Td≥30` 上限 2，否则 4，另受 `u` 限制。得到 `v=u−b` 和 `Gd=K(u)−K(v)`。
3. 吸收实际转矩 `a=min(A,2,r)`，得 `z=r−a`、`Wa=K(r)−K(z)`。
4. 接触冲量 `j=sign(v−z)·min(|v−z|/2,N/2)`。双轴末速为 `v−j,z+j`，残差为其差。试算动能减末动能为耗散 `L`，另核对 `v+z` 守恒。`N=0` 记 `DETACHED`，否则残差为零记 `STICK`，其余记 `SLIP`，且绝对残差达到 4 锁定。独立接触拍把外部重给试算速度造成的动能差单列为 `boundary_energy`。
5. 母线外排 `q=min(S,E+Wa)`，余额 `E_end=E+Wa−q`，电压平方 `V2=2·E_end`。余额达到 4 判过压。
6. 双热体先加热再散热。开启冷却时电机、盘分别最多散出 2 J、5 J，且温度最低到环境温度。冷却失效及末温达到 42 °C 各产生独立锁因。锁因次序为 `DETACHED`、`SLIP_LIMIT`、`BUS_OVERVOLTAGE`、`COOLING_LOSS`、`MOTOR_HOT`、`DISC_HOT`。
7. 联合拍核对期初动能、热储能、母线储能与牵引输入之和，等于期末三项储能加接触耗散、母线外排、两个散热汇与隔离卸能。独立台按各自机械与储能边界核账。保持拍的牵引、加载和接触耗散均为零，母线仍可外排、热体仍可散热。

## 持久化与复演

SQLite 以 WAL、外键和 500 ms 忙等待运行。场景头部、冻结配置、事件、回执、三张业务状态表、三张逐拍账页在同一事务提交。复归只增加版本，每个工作或保持拍同时增加拍号。每场景最多 100 件已提交事件。同键同正文返回历史回执，同键异文返回 `EVENT_CONFLICT`。`VERSION_CONFLICT` 和 `TICK_CONFLICT` 区分并发版本和预期拍错误。`INVALID_STATE` 表示操作在当前保护态不适用，`RESET_BLOCKED` 的 `detail` 给出阻断条件。拒绝为 JSON 错误且退出非零。

`inspect` 展示按拍号定位的分账以及历史回执。`audit` 读取源库快照，使用临时库按原提交顺序重算，包括闭锁拍。审计比较逐版本回执、各账页与最终状态，差异报告给出版本、实体和字段。

首版扩展边界包括异径轮滚接触、双轴共享滚轮、分级母线受纳、冷却回路余热、盘面热梯度、合成测速见证、速度闭环跟踪和轴系扭振。实验范围为固定滚轮上的教学台架仿真。
