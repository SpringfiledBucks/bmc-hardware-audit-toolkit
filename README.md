# BMC 硬件批量巡检

[English](README.en.md)

面向服务器带外管理接口的只读硬件巡检工具。支持 Redfish HTTPS、IPMI 和本地 fixture，以统一的观测结构记录设备、传感器及组件状态，区分异常、未知与采集失败。

## 快速开始

Python 3.10+，核心代码仅依赖标准库。示例使用 fixture，不访问真实设备。

```bash
python bmc_audit.py --inventory demo/targets.csv --config demo/custom.json --workers 3 --output output/batch
```

打开 `output/batch/report.html`，同时可检查 `devices.csv`、`report.csv` 与 `observations.json`。

## 处理流程

```text
CSV targets ──► Redfish / IPMI / fixture ──► observations ──► profile ──► reports
```

- [`bmc_audit_core/audit.py`](bmc_audit_core/audit.py) 负责 Redfish、IPMI 与 fixture 采集。实际请求限定明确目标和读取范围；Redfish 限定 HTTPS 同源资源、请求数及超时，不执行电源或固件变更。
- [`bmc_audit_core/batch.py`](bmc_audit_core/batch.py) 校验设备清单，限制线程池并发，隔离单设备错误，按可用观测与失败类型汇总设备状态。
- [`bmc_audit_core/profile.py`](bmc_audit_core/profile.py) 校验组件、字段与规则，依据公开属性和实测值评价阈值。观测状态包括 observed、anomaly、unknown、unsupported、failed；[`report_view.py`](bmc_audit_core/report_view.py) 生成报告视图。

## 演示

三台 fixture 设备中，`demo-server-01` 的 31 °C 读数超过 30 °C 上限，`demo-server-02` 含接口采集失败，`demo-server-04` 的 30 °C 处于允许边界。

![示例报告](docs/screenshots/custom-report.png)

## 测试与文档

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

[验收记录](docs/verification.json)记载 70 项测试通过。验收包括 fixture、批处理边界、告警与输出，以及 wheel 安装后运行。真实设备访问未验证。

- [使用手册](docs/usage.md)
- [巡检字段与告警规则](docs/profile.md)
- [报告模板](docs/report-template.md)
