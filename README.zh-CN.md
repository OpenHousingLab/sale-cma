# sale-cma

[English](README.md) · [怎么判断可比成交](references/method.md) · [示例报告](examples/report.zh.html)

**一个供研究参考的项目。** 它展示怎么让 AI 根据房源数据回答「这套房值多少」，并把理由讲清楚：低、中、高三个数，依据是哪几套成交，什么情况会改变这个数。可以复制下来，看它怎么做，再按自己的市场去改。

项目分两部分。一份写好的方法，告诉 AI 有经验的经纪人怎么看可比成交；一个小的 Python 程序，负责整理房源数据、拦下证据撑不住的结论，并生成报告。

它适用于公寓（condo）、联排和独栋，按大波士顿的市场写成。

> **这是参考项目，不是成品工具。** 不提供技术支持，也不保证适合你的市场和数据。里面的地址和房源全部是编的。它给出的价格，请自己核实。它不是正式评估（appraisal）。

## 想跑起来需要什么

- 你有权使用的房源数据，存成 CSV 表格。Excel 文件请先另存为 CSV。如果你有符合 RESO Web API 标准的房源接口，程序也可以自己去取。
- Claude Code、Codex，或其他能读文件、跑命令的 AI 工具。
- Python 3.11 或更新版本，不用装别的东西。

项目里不含任何真实房源数据，也不提供获取数据的权限。

**先确认一件事：** 看清数据来源的使用条款，确认可以这样用，包括交给 AI 服务处理。网上能看到，不等于可以随便用。除了可选的 `fetch` 取数命令，程序不联网；但 AI 读到的内容会发给它的服务商。

## 先看示例

下载项目，用浏览器打开 `examples/report.zh.html`。想自己重新生成一遍：

```sh
python scripts/sale_cma.py prepare --subject examples/subject.json --input examples/listings.csv --out cases/demo-evidence.json
python scripts/sale_cma.py report --evidence cases/demo-evidence.json --decision examples/decision.zh.json --lang zh --out cases/demo-report.html
```

## 用自己的数据试

1. 用你的 AI 工具打开这个文件夹。
2. 新建 `cases/my-home/`，把房源表格放进去。Git 会忽略这个文件夹。
3. 对它说：

   > 读 SKILL.md，告诉我这套房值多少。2 室 2 卫公寓，约 1,050 平方英尺，一个车库位，管理费每月 465 美元。我还没进去看过。房源数据在 cases/my-home/。

表格里放同一类房子、最近约 18 个月、所有状态的房源。**过期、取消和撤下的一定要包含。** 它们能帮你看出哪些要价没有换来成交。

AI 会回来问你几个问题，多半是装修状况。报告给客户之前，请自己看一遍可比成交和调整理由。你确认之前，报告上会一直标着「草稿」。

## 它会怎么处理你的表格

- 估价只用已经过户的成交，挂牌价进不来
- 按签约那天算成交时间。数据里没有签约日期时，用过户日期代替，并标明是估算
- 同一套房撤下又重新挂牌，会接起来算，看得到真实的在市天数和最初的要价
- 卖家补贴给买家的钱，会从成交价里扣掉
- 有收入限制的房子、法拍、遗产出售这类可能不是正常市场价的成交，会标出来
- 自己判断证据有多强。证据不够，就不让你给一个看起来很精确的窄区间
- 参考成交有三套或以上时，告诉你去掉任意一套，调整后价格的中位数会变多少
- 没人进屋看过时，必须写出「如果装修比想的差」会怎样
- 读不懂的行会列出来，不会悄悄丢掉

它不看照片、不判断装修档次，也代替不了经纪人的判断。这些由 AI 和你来做，理由会写在报告里。出价多少、挂牌多少是后面的决定，它不管。

## 用自己的接口取数据

在终端里设置密钥，不要贴到聊天里，也不要存进这个文件夹。

```sh
export SALE_CMA_TOKEN="your token"          # macOS、Linux
$env:SALE_CMA_TOKEN = "your token"          # Windows PowerShell

python scripts/sale_cma.py fetch --subject cases/my-home/subject.json --base-url https://YOUR-PROVIDER/PATH/Property --out cases/my-home/raw.json
```

接口地址由你的数据服务商提供。权限可能要申请，也可能收费。

## 隐私

报告里有地址，请私下发送，并遵守数据来源的使用条款。[客户报告的注意事项](references/client-report.md)（英文）写了报告该怎么措辞，比如只描述房子，不描述什么人住在那里。

## 运行测试

```sh
python -m unittest discover -s tests
```

[MIT 许可证](LICENSE)
