# Lower price cutoff: evidence from listing text

Aggregates only: this document contains no individual rows and no description text.

## Question

The profile ([data-profile.md](data-profile.md), "Cutoff candidates") shows 32,895 listings at
`price` = 0 and 13,420 at 1–999. Are low prices real prices, or a down payment / monthly
payment entered in the price field?

## Method

A one-off local measurement (`scripts/measure_price_text.py`, committed so the measurement can be re-run) read only `id`,
`price` and `description` from the raw CSV and, for each price band, counted descriptions
matching each term (case-insensitive regex). It printed counts only and wrote nothing.

Terms: `\bdown\b`, `per month`, `/mo\b`, `\bmonthly\b`, `financ`, `payments?`.
"Any term" counts a listing once even if it matches several terms.
Bands include both ends; % is of listings in the band.

## Counts

| Price band | 0 | 1–99 | 100–499 | 500–999 | 1,000–1,999 | 5,000–14,999 (baseline) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Rows | 32,895 | 3,327 | 5,872 | 4,221 | 6,662 | 133,463 |
| Null description | 6 (0.0 %) | 0 (0.0 %) | 0 (0.0 %) | 2 (0.0 %) | 3 (0.0 %) | 21 (0.0 %) |
| `\bdown\b` | 16,669 (50.7 %) | 1,915 (57.6 %) | 5,099 (86.8 %) | 2,489 (59.0 %) | 1,445 (21.7 %) | 29,297 (22.0 %) |
| `per month` | 466 (1.4 %) | 16 (0.5 %) | 505 (8.6 %) | 184 (4.4 %) | 56 (0.8 %) | 2,118 (1.6 %) |
| `/mo\b` | 14 (0.0 %) | 18 (0.5 %) | 795 (13.5 %) | 450 (10.7 %) | 44 (0.7 %) | 1,305 (1.0 %) |
| `\bmonthly\b` | 4,503 (13.7 %) | 1,224 (36.8 %) | 3,922 (66.8 %) | 1,538 (36.4 %) | 203 (3.0 %) | 10,906 (8.2 %) |
| `financ` | 27,615 (83.9 %) | 1,966 (59.1 %) | 4,606 (78.4 %) | 2,303 (54.6 %) | 1,266 (19.0 %) | 58,252 (43.6 %) |
| `payments?` | 15,271 (46.4 %) | 1,799 (54.1 %) | 5,104 (86.9 %) | 2,176 (51.6 %) | 1,106 (16.6 %) | 21,666 (16.2 %) |
| **any term** | 28,731 (87.3 %) | 2,117 (63.6 %) | 5,445 (92.7 %) | 2,788 (66.1 %) | 1,770 (26.6 %) | 64,628 (48.4 %) |

## Baseline

Dealers often write "financing available" whatever the price, so a raw match rate means
little on its own. The 5,000–14,999 band shows the normal rate for ordinarily priced cars:
`financ` appears in 43.6 % of them, which makes it a weak signal. `\bmonthly\b` (8.2 %) and
`/mo\b` (1.0 %) are rare at normal prices, so they discriminate better.

## Findings

- **1–999:** well above the baseline on payment terms. In 100–499, 66.8 % mention
  "monthly" (about 8× the baseline) and 13.5 % use "/mo" (about 13×); in 500–999,
  36.4 % and 10.7 %. Many of these prices look like a down payment or monthly payment
  rather than the price of the car.
- **1,000–1,999:** at or below the baseline on every term (26.6 % match any term, against
  48.4 %). These look like real prices for cheap cars.
- **0:** highest `financ` rate (83.9 %) but low "/mo" (0.0 %) and "monthly" (13.7 %): consistent
  with dealer listings that leave the price blank rather than with payment amounts. Not a
  usable price either way.

## Conclusion

A lower price cutoff of **1,000** is supported: the payment-term rate is clearly elevated
below 1,000 and at or below the baseline from 1,000 upward. Rows with `price` < 1,000
(46,315 listings, 10.85 % of rows, including `price` = 0) are not usable as sale prices.

## Limitation

These are keyword matches, not a check that the listed price is the payment. A match does
not prove a listing's price is a payment amount, and `\bdown\b` also matches unrelated
phrases (for example "broke down"). The counts are evidence about price bands, not a label
for individual listings.
