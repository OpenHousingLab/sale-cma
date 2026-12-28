# sale-cma

[简体中文](README.zh-CN.md) · [Full method](references/method.md) · [Running it](docs/running.md)

**What is this home worth, and which sales say so?** This project shows one way to have an AI agent answer that question from listing data. It writes down how a real estate agent reads comparable sales, so the AI follows the same steps and shows its reasons.

It covers condos, townhouses and single-family homes, and is written for Greater Boston.

> **This is a reference to study, not a finished product.** Copy it, see how it works, and change it for your own market. It includes no real listings and no access to any. It comes without support or a promise that it fits your data. Check any value it suggests yourself. It is not an appraisal.

## What the answer looks like

[<img src="examples/report.png" width="720" alt="Sample report for a fictional condo: most likely value $680,000, range $660,000 to $700,000, based on five closed sales, with a note that $719,000 is not supported">](examples/report.png)

The home and every sale in this report are made up. The full version also lists each sale, every adjustment with its reason, and what would change the number. To read it, download the project and open `examples/report.html` in a browser.

## How it thinks about value

**1. The value comes from closed sales.** Those are prices buyers paid. An asking price is what a seller hopes for, so it is used for background and never goes into the value.

**2. The date that counts is the day the price was agreed.** A sale that closed in June may carry an April price. If the agreement date is missing, the closing date stands in and is marked as an estimate.

**3. Find the same kind of home first, then adjust.** A condo in an older walk-up and one in a new elevator building are different markets, even on the same street. No adjustment fixes a comp from the wrong market.

**4. Adjust one difference at a time.** Size, parking, floor and fee each get their own amount and reason. Add them up without letting a plus cancel a minus. Above about 20 percent of the price, look for a better comp.

**5. Condition can move the number a lot.** Two homes that match on paper can sell far apart. Look at the kitchen and baths of every comp. If nobody has been inside the home, say so and show what the value would be if it is more dated than expected.

**6. Homes that did not sell matter too.** A home taken down and listed again a few weeks later may look new. Joined together, the two listings show the real time on the market and the first asking price.

**7. Some sales mean something else.** A sale between relatives, a foreclosure or an income-restricted home may not show an open-market price. Leave it out unless there is a stated reason to keep it.

**8. Thin evidence gets a wide range.** With few similar sales, a narrow range only looks exact. The report says how strong the evidence is, and the script refuses a range that is too narrow for it.

The [full method](references/method.md) has the details, including starting amounts for adjustments. Those amounts come from work in Greater Boston. Replace them with your own.

## Who does what

- **The method** tells the AI what to look at and in what order.
- **A small Python script** sorts the listing data, keeps asking prices out of the value, refuses a range the evidence cannot support, and builds the report.
- **You** confirm the condition, the comps and the adjustments. The report stays marked as a draft until you do.

What to list the home for and what to offer are later decisions. This project does not make them.

## Try it

You need Python 3.11 or later, an AI coding agent such as Claude Code or Codex, and listing data you are allowed to use.

1. Download the project and open the folder in your AI agent.
2. Save your listing data as a CSV file in `cases/my-home/`. Include all statuses from about the past 18 months, and keep the homes that did not sell.
3. Ask:

   > Read SKILL.md and tell me what this home is worth. 2 bed, 2 bath condo, about 1,050 square feet, one garage space, fee $465 a month. I have not been inside yet. The listing data is in cases/my-home/.

[Running it](docs/running.md) covers rebuilding the sample, using your own listing API, and the tests.

## Data and privacy

Make sure the terms of your data source let you use the data this way, including with an AI service. Being able to see a listing online does not settle that. Whatever the AI reads is sent to its provider.

Reports contain addresses, so send them privately. The [notes for client reports](references/client-report.md) explain how to word one. Describe the home, not who should live there.

[Home selling guides for Greater Boston at Kelly Sells Boston](https://kellysellsboston.com/en/sell/)

[MIT license](LICENSE)
