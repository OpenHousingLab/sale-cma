# Running sale-cma

[简体中文](running.zh-CN.md) · [Back to the project page](../README.md)

Run every command from the project folder. You need Python 3.11 or later. There is nothing else to install.

## Rebuild the sample report

```sh
python scripts/sale_cma.py prepare --subject examples/subject.json --input examples/listings.csv --out cases/demo-evidence.json
python scripts/sale_cma.py report --evidence cases/demo-evidence.json --decision examples/decision.json --out cases/demo-report.html
```

## Your listing file

- Save an Excel file as CSV first.
- Put it in `cases/my-home/`. Git ignores the `cases/` folder.
- Include the same kind of home, all statuses, from about the past 18 months. Keep the expired, canceled and withdrawn listings. They show asking prices that did not lead to a sale.

## What the script checks

- Uses closed sales only for the value
- Dates each sale by the day the price was agreed. If the data has no agreement date, it uses the closing date and marks it as an estimate
- Joins listings of the same home when the break between them is shorter than 60 days, and counts only the days it was on the market
- Takes seller concessions off the sold price
- Marks sales that may not be open-market, such as income-restricted homes, foreclosures and estate sales
- Works out how strong the evidence is, and refuses a range that looks more exact than the sales allow
- With three or more sales, shows how far their median adjusted price moves when any one is left out
- Asks for "what if" cases when nobody has been inside the home
- Lists rows it could not read, so nothing disappears silently

It does not read photos or decide condition.

## Use your own listing API

If you have access to a listing API that follows the RESO Web API standard, the script can pull the data for you. Your data provider supplies the address. Access may need approval and may cost money.

First create `cases/my-home/subject.json`, using `examples/subject.json` as a guide. Put the ZIP codes you want to search in `zips`.

Set the token in your terminal. Do not paste it into a chat or a file in this folder.

```sh
export SALE_CMA_TOKEN="your token"          # macOS, Linux
$env:SALE_CMA_TOKEN = "your token"          # Windows PowerShell

python scripts/sale_cma.py fetch --subject cases/my-home/subject.json --base-url https://YOUR-PROVIDER/PATH/Property --out cases/my-home/raw.json
```

Only `fetch` goes online. The other commands work on files on your computer.

## Run the tests

```sh
python -m unittest discover -s tests
```
