# sale-cma

[简体中文](README.zh-CN.md) · [How sales are judged](references/method.md) · [Sample report](examples/report.html)

**A project to study.** It shows one way to have an AI agent answer "what is this home worth?" from listing data and explain the answer: a low, a likely and a high value, the sales behind them, and what would change the number. Copy it, read how it works, and change it for your own market.

The project has two parts. A written method tells the AI how an experienced agent reads comparable sales. A small Python script sorts the listing data, blocks conclusions the evidence does not support, and builds the report.

It covers condos, townhouses and single-family homes, and is written for Greater Boston.

> **This is a reference, not a finished product.** It comes without support or a promise that it fits your market or your data. Every address and listing in it is made up. Check any value it suggests yourself. It is not an appraisal.

## What you need to run it

- Listing data you are allowed to use, as a CSV file. Save an Excel file as CSV first. If you have access to a listing API that follows the RESO Web API standard, the script can pull the data for you.
- Claude Code, Codex or another AI coding agent that can read files and run commands.
- Python 3.11 or later. There is nothing else to install.

This project does not include real listing data or access to any.

**Check first:** read the terms of your data source and make sure they let you use the data this way, including with an AI service. Being able to see a listing online does not settle that. Apart from the optional `fetch` command, the script never goes online. Anything the AI reads is still sent to its provider.

## Try it

Download the project and open `examples/report.html` in a browser. To rebuild it yourself:

```sh
python scripts/sale_cma.py prepare --subject examples/subject.json --input examples/listings.csv --out cases/demo-evidence.json
python scripts/sale_cma.py report --evidence cases/demo-evidence.json --decision examples/decision.json --out cases/demo-report.html
```

## Try it on your own data

1. Open this folder in your AI coding agent.
2. Create `cases/my-home/` and put your listing file there. Git ignores that folder.
3. Ask:

   > Read SKILL.md and tell me what this home is worth. 2 bed, 2 bath condo, about 1,050 square feet, one garage space, fee $465 a month. I have not been inside yet. The listing data is in cases/my-home/.

Include the same kind of home, all statuses, from about the past 18 months. **Keep the expired, canceled and withdrawn listings.** They show asking prices that did not lead to a sale.

The agent will come back with questions, usually about condition. Review the comps and adjustments yourself before the report goes to a client. It is marked as a draft until you do.

## What it does with your data

- Uses closed sales only for the value. An asking price cannot get in
- Dates each sale by the day the price was agreed. If the data has no agreement date, it uses the closing date and marks it as an estimate
- Joins listings of the same home when it was taken down and listed again, so you see the real time on the market and the first asking price
- Takes seller concessions off the sold price
- Marks sales that may not be open-market, such as income-restricted homes, foreclosures and estate sales
- Works out how strong the evidence is, and refuses a range that looks more exact than the sales allow
- With three or more sales, shows how far their median adjusted price moves when any one is left out
- Asks for "what if" cases when nobody has been inside the home
- Lists rows it could not read, so nothing disappears silently

It does not read photos, decide condition, or replace a broker's judgment. The AI agent and you do that part, and the report shows the reasons. It also stays out of two later decisions: what to offer and what to list for.

## Using your own API access

Set the token in your terminal. Do not paste it into a chat or a file in this folder.

```sh
export SALE_CMA_TOKEN="your token"          # macOS, Linux
$env:SALE_CMA_TOKEN = "your token"          # Windows PowerShell

python scripts/sale_cma.py fetch --subject cases/my-home/subject.json --base-url https://YOUR-PROVIDER/PATH/Property --out cases/my-home/raw.json
```

Your data provider supplies the address. Access may need approval and may cost money.

## Privacy

Reports contain addresses. Send them privately and follow the terms of your data source. The [notes for client reports](references/client-report.md) explain how to word one, including describing the home and not the people.

## Tests

```sh
python -m unittest discover -s tests
```

[MIT license](LICENSE)
