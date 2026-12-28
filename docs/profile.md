# BMC 巡检配置

示例见 [demo/custom.json](../demo/custom.json)。从仓库根目录运行

```powershell
python bmc_audit.py --fixture demo/redfish.json --config demo/custom.json --output output/custom
```

输出 observations.json，配置 report 时另生成 report.html、report.csv。示例选择系统序列号、型号、厂商和传感器名称、读数、单位。温度传感器 Demo Temperature 的 31 Cel 超过 30 Cel，结果为 anomaly。真实设备的访问参数见 README。

## 配置说明

version 固定为字符串 `"1"`。checks 按组件列出需要输出的字段，省略的组件不会主动读取。访问子资源仍需先发现父资源。fields 将自定义字段名映射到设备公开属性。rules 按顺序检查值，首个命中的规则给出异常原因。report 配置报告列、筛选和显示格式，详见 README。

| 组件 | 标准字段 |
| --- | --- |
| system | serial_number、model、manufacturer、health |
| sensor | name、reading、units、health |
| fan | name、reading、health |
| power | name、capacity_watts、health |
| disk | serial_number、capacity_bytes、health |
| event | severity、count |
| fru | serial_number、model、manufacturer |

自定义属性通过 fields 指定。系统支持 SerialNumber、Model、Manufacturer、Status.Health、PowerState、BiosVersion、HostName。传感器支持 Name、Id、Reading、ReadingUnits、Status.Health、ReadingType。其余属性见 [profile.py](../bmc_audit_core/profile.py) 的 PROPERTIES。属性路径从发现的资源对象读取。日志仅开放 Severity，不导出消息正文。

reason 可嵌入 {value}、{max}、{min} 或 {equals} 引用实测值及规则中的对应参数。

规则以 component 和 field 指定检查字段，reason 填写告警原因。min、max 为允许区间的下限和上限，等于边界时正常。equals 在值相等时告警，allowed 在值不在允许列表时告警。可用 name 匹配资源 Name 或 Id，用 unit 匹配 ReadingUnits。规则仅作用于取得的值，缺失字段保留未知状态。单位和名称按原文匹配。多条条件放在一条规则中时，任一条件触发即告警。

```json
{
  "version": "1",
  "checks": {"sensor": ["name", "reading", "units"]},
  "rules": [
    {"component": "sensor", "field": "reading", "max": 80,
     "unit": "Cel", "name": "CPU Temp", "reason": "CPU 温度过高"}
  ]
}
```

Redfish 支持系统、传感器、风扇、电源、磁盘和事件。IPMI 支持 FRU、传感器和事件计数。Redfish 使用 system 表示系统资产，IPMI 使用 fru。协议不支持的检查项记录 unsupported。IPMI 传感器读数在配置模式下解析为数值，常见的 degrees C 单位转换为 Cel。不同厂商的传感器名称和单位可能不同，需按设备返回值配置。IPMI 的事件严重程度及磁盘、电源、风扇资源无法通过当前命令独立获取。


Redfish 的 event.count 优先使用日志服务返回的集合总数。若设备只返回部分分页数据且缺少总数，标为 unknown。日志条数按各日志服务分别统计。
