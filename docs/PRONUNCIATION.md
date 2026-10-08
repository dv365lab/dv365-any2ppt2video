# 全局配音读法规则

统一文件是项目根目录的 `config/pronunciation.json`。“PPT 转视频”和“资料生成 PPT / 视频”顶部的“配音读法规则…”按钮都打开这个文件。

每个口播段生成配音前都会重新读取文件；保存修改后，尚未开始配音的段落自动使用新规则，无需重启。已经生成的视频需要重新运行才能改变声音，缓存按新读法查找，只重配实际朗读文本改变的段落。PPT、Notes、字幕保留原文，校对表同时展示读法预览。

## 默认效果

| 原文 | 配音文本 |
|---|---|
| `0x1000` | 十六进制 一 零 零 零 |
| `0X00aF` | 十六进制 零 零 A F |
| `0x00_10` | 十六进制 零 零 一 零 |
| `IOMMU` | I O M M U |
| `AXI` | A X I |
| `DDR4` | D D R 四 |

十六进制保留前导零，A–F 按字母读，分组下划线不朗读。非法的 `0x12GH`、单独的 `0x` 和标识符中的 `addr_0x1000` 不会被部分转换。

独立大写缩写自动逐字母读，如 FPGA、MMIO、SRAM。混合大小写名称 PCIe、NVMe、SoC 可在 `terms` 指定；普通英文单词和方法名不会全部自动拆字母。

## 追加规则的预定格式

在 `terms` 追加固定读法；在 `regex_rules` 追加通用规则对象。下面示例展示两种通用规则：文字替换与逐字符读，可按需复制条目追加，保留自己已有的内容。

```json
{
  "schema_version": 1,
  "read_hex": true,
  "hex_prefix": "十六进制",
  "spell_uppercase_acronyms": true,
  "case_sensitive_terms": false,
  "terms": {
    "IOMMU": "I O M M U",
    "AXI": "A X I",
    "MyIP": "M Y I P",
    "GHz": "吉赫兹"
  },
  "regex_rules": [
    {
      "name": "MHz 单位",
      "pattern": "(\\d+)MHz",
      "replacement": "\\g<1> 兆赫兹"
    },
    {
      "name": "二进制逐位",
      "pattern": "(?<![A-Za-z0-9_])0[bB](?P<data>[01]+)(?![A-Za-z0-9_])",
      "mode": "spell_characters",
      "group": "data",
      "prefix": "二进制"
    }
  ]
}
```

- `terms`：键为原文，值为读法；例如追加 `"NPU":"N P U"`。默认不区分大小写，所以 `iommu` 与 `IOMMU` 共用读法。
- 文字替换：`mode` 默认 `replace`，`pattern` 为正则，`replacement` 可引用捕获组。示例将 `200MHz` 改为“200 兆赫兹”。
- 逐字符读：`mode=spell_characters`，`group` 选择要逐位读的分组，`prefix` 添加前缀。示例将 `0b0010` 读为“二进制 零 零 一 零”。数字用零、一、二等，字母转大写，忽略分组下划线和空格。
- `group` 可用数字序号，0 表示整个匹配，也可用正则中的命名分组。每条规则可写 `case_sensitive=false`，默认正则区分大小写。

JSON 字符串中的反斜线写成 `\\`，条目之间加逗号，最后一条后不加逗号，不支持注释。配置不执行 Python 或其他代码。保存为 UTF-8，带 BOM 也可读取。

## 通用设置与优先级

`read_hex` 控制十六进制逐位读，`hex_prefix` 设置前缀，`spell_uppercase_acronyms` 控制自动缩写读法，`case_sensitive_terms` 控制术语大小写。`schema_version` 保持 1。

内置术语、全局文件、本次 `--pron-map` 依次合并，同名后者覆盖前者。开启十六进制规则时，其他规则不能吞掉或部分改写合法十六进制数；其余从左到右匹配，同位置按“自定义正则的列表顺序 → 固定术语最长匹配 → 自动缩写”选择。替换结果不再执行一次规则，避免链式改写。

`--pron-map` 兼容原平面术语 JSON，也可指定上述格式作为本次覆盖。`--no-default-pron` 显式关闭全局规则与内置术语，本次指定的规则仍有效。Edge、OpenAI 兼容接口、命令行 TTS 和 Azure 使用统一转换；已有 phoneme 对象在 Azure 使用音素，其他后端使用 `text` 回退。

字幕切分会保护命中的读法标记；很长的数据标记允许超过单条字幕的建议长度，保持数值完整。规则错误会报告文件或规则位置，停止当前配音，已生成的有效音频缓存保留。
