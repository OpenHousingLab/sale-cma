# 运行 sale-cma

[English](running.md) · [回到项目首页](../README.zh-CN.md)

所有命令都在项目文件夹里运行。需要 Python 3.11 或更新版本，不用装别的东西。

## 重新生成示例报告

```sh
python scripts/sale_cma.py prepare --subject examples/subject.json --input examples/listings.csv --out cases/demo-evidence.json
python scripts/sale_cma.py report --evidence cases/demo-evidence.json --decision examples/decision.zh.json --lang zh --out cases/demo-report.html
```

## 准备房源表格

- Excel 文件请先另存为 CSV。
- 放进 `cases/my-home/`。Git 会忽略 `cases/` 文件夹。
- 表格里放同一类房子、最近约 18 个月、所有状态的房源。过期、取消和撤下的一定要包含，它们能帮你看出哪些要价没有换来成交。

## 程序会检查什么

- 估价只用已经过户的成交
- 按签约那天算成交时间。数据里没有签约日期时，用过户日期代替，并标明是估算
- 同一套房撤下又重新挂牌，中间隔了不到 60 天的，会接起来算，只累计真正挂在市场上的天数
- 卖家补贴给买家的钱，会从成交价里扣掉
- 有收入限制的房子、法拍、遗产出售这类可能不是正常市场价的成交，会标出来
- 自己判断依据有多强。依据不够，就不接受看起来很精确的窄区间
- 参考成交有三套或以上时，告诉你去掉任意一套，调整后价格的中位数会变多少
- 没人进屋看过时，必须写出「如果房况不同」会怎样
- 读不懂的行会列出来，不会悄悄丢掉

它不看照片，也不判断房况。

## 用自己的接口取数据

如果你有符合 RESO Web API 标准的房源接口，程序可以自己去取。接口地址由你的数据服务商提供。权限可能要申请，也可能收费。

先参照 `examples/subject.json`，建好 `cases/my-home/subject.json`，把要搜索的邮编填进 `zips`。

在终端里设置密钥，不要贴到聊天里，也不要存进这个文件夹。

```sh
export SALE_CMA_TOKEN="your token"          # macOS、Linux
$env:SALE_CMA_TOKEN = "your token"          # Windows PowerShell

python scripts/sale_cma.py fetch --subject cases/my-home/subject.json --base-url https://YOUR-PROVIDER/PATH/Property --out cases/my-home/raw.json
```

只有 `fetch` 会联网，其他命令只处理你电脑上的文件。

## 运行测试

```sh
python -m unittest discover -s tests
```
