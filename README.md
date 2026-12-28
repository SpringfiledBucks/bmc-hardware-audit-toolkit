# BMC 硬件批量巡检

按设备清单通过 Redfish 或 IPMI 批量读取硬件信息和传感器读数。报告按设备列出温度超限、硬件异常和采集失败，方便定位到具体组件。

## 运行示例

在项目根目录用 Python 3.10 或更高版本巡检 3 台模拟设备。示例使用 Python 标准库。

```powershell
python bmc_audit.py --inventory demo/targets.csv `
  --config demo/custom.json --workers 3 --output output/batch
```

打开 `output/batch/report.html` 查看异常，或用 `report.csv` 筛选记录。`devices.csv` 每台设备一行，`observations.json` 保存各项读数和状态。

## 自定义批量巡检

复制[设备清单](demo/targets.csv)和[巡检配置](demo/custom.json)，把 `--inventory` 和 `--config` 指向副本。

| 要改什么 | 配置方法 |
| --- | --- |
| 设备与并发 | CSV 每台一行，填写唯一编号 `asset_id`、采集方式 `provider` 和目标 `target`。用 `timeout` 设置超时秒数，用 `--workers` 设置同时巡检的台数。 |
| 巡检项 | 在 `checks` 中选组件和字段。Redfish 可查系统、传感器、风扇、电源、磁盘和事件。IPMI 可查 FRU、传感器和事件数。 |
| 自定义字段 | 在 `fields` 中将字段名映射到设备属性。示例用 `fields.system.maker` 读取 Redfish 的 `Manufacturer`。 |
| 告警 | 在 `rules` 中按传感器名称 `name` 和单位 `unit` 设上下限。将温度规则的 `max` 从 `30` 改为 `35`，超过 35 °C 时告警。 |
| 报告 | 在 `report` 中改标题、列名和筛选条件。将 `group_by` 从 `asset_id` 改为 `component` 可按组件分组。 |

[巡检字段与告警规则](docs/profile.md) · [报告模板](docs/report-template.md)

### 巡检自己的设备

在清单中将 `provider` 从 `fixture` 改为 `redfish` 或 `ipmi`。Redfish 的 `target` 填 HTTPS 地址，IPMI 填主机名或 IPv4 地址，并在本机安装 `ipmitool`。

通过环境变量 `BMC_USER` 和 `BMC_PASSWORD` 提供本批设备共用的账号和密码，在运行命令中加上 `--allow-live`。

## 示例报告

demo-server-01 测得 31 °C，超过 30 °C 上限。demo-server-02 的系统和传感器接口请求失败。demo-server-04 测得 30 °C，刚好达到上限，未触发告警。

![硬件巡检异常清单，按设备显示温度告警和两项接口请求失败](docs/screenshots/custom-report.png)
