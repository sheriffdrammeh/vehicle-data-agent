# Data profile: Craigslist used vehicles

Produced with pandas 3.1.2, pyarrow 26.0.1.  
Source: Craigslist used cars dataset (CC BY 4.0).  
Aggregates only: this report contains no individual rows and no free text. `model` is profiled by null rate and distinct count only.

## Overview

| Metric | Value |
| :--- | ---: |
| Source file | vehicles.csv |
| File size | 1.3 GiB (1,447,955,215 bytes) |
| Columns in header | 26 |
| Columns loaded | 19 |
| Columns never read | `url`, `region_url`, `VIN`, `image_url`, `description`, `lat`, `long` |
| Parsed rows | 426,880 |
| Null `id` | 0 |
| Distinct `id` | 426,880 |
| Duplicate rows by `id` (beyond first occurrence) | 0 |
| `id` values occurring more than once | 0 |

## Columns

| Column | Dtype | Nulls | Null % | Distinct (non-null) |
| :--- | :--- | ---: | ---: | ---: |
| `id` | Int64 | 0 | 0.00 % | 426,880 |
| `region` | category | 0 | 0.00 % | 404 |
| `price` | float64 | 0 | 0.00 % | 15,655 |
| `year` | float64 | 1,205 | 0.28 % | 114 |
| `manufacturer` | category | 17,646 | 4.13 % | 42 |
| `model` | str | 5,277 | 1.24 % | 29,667 |
| `condition` | category | 174,104 | 40.79 % | 6 |
| `cylinders` | category | 177,678 | 41.62 % | 8 |
| `fuel` | category | 3,013 | 0.71 % | 5 |
| `odometer` | float64 | 4,400 | 1.03 % | 104,870 |
| `title_status` | category | 8,242 | 1.93 % | 6 |
| `transmission` | category | 2,556 | 0.60 % | 3 |
| `drive` | category | 130,567 | 30.59 % | 3 |
| `size` | category | 306,361 | 71.77 % | 4 |
| `type` | category | 92,858 | 21.75 % | 13 |
| `paint_color` | category | 130,203 | 30.50 % | 12 |
| `county` | category | 426,880 | 100.00 % | 0 |
| `state` | category | 0 | 0.00 % | 51 |
| `posting_date` | datetime64[us, UTC] | 68 | 0.02 % | 333,355 |

`posting_date` is shown after parsing to UTC timestamps; nulls there include unparseable values (see Posting date).

## Numeric columns

| Column | Non-null | Min | P1 | P50 | P99 | Max | Non-integer values |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `price` | 426,880 | 0 | 0 | 13,950 | 66,995 | 3,736,928,711 | 0 |
| `year` | 425,675 | 1900 | 1967 | 2013 | 2020 | 2022 | 0 |
| `odometer` | 422,480 | 0 | 2 | 85,548 | 280,000 | 10,000,000 | 0 |

### Suspicious values

| Check | Rows | % of rows |
| :--- | ---: | ---: |
| `price` = 0 | 32,895 | 7.71 % |
| `price` > 1,000,000 | 53 | 0.01 % |
| `odometer` = 0 | 1,965 | 0.46 % |
| `odometer` > 1,000,000 | 576 | 0.13 % |
| `year` < 1900 | 0 | 0.00 % |
| `year` > posting year (local) | 133 | 0.03 % |
| `year` not comparable (year or posting date missing) | 1,205 | 0.28 % |

## Posting date

| Metric | Value |
| :--- | ---: |
| Earliest (UTC) | 2021-04-04T07:00:25+00:00 |
| Latest (UTC) | 2021-05-05T04:24:09+00:00 |
| Null in source | 68 (0.02 %) |
| Present but unparseable | 0 |

### UTC offsets in source strings

| Offset | Rows | % of rows |
| :--- | ---: | ---: |
| `-0400` | 191,659 | 44.90 % |
| `-0500` | 100,129 | 23.46 % |
| `-0700` | 97,559 | 22.85 % |
| `-0600` | 31,027 | 7.27 % |
| `-0800` | 3,474 | 0.81 % |
| `-1000` | 2,964 | 0.69 % |
| _(none / null)_ | 68 | 0.02 % |

## Top values

### `manufacturer`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| ford | 70,985 | 16.63 % |
| chevrolet | 55,064 | 12.90 % |
| toyota | 34,202 | 8.01 % |
| honda | 21,269 | 4.98 % |
| nissan | 19,067 | 4.47 % |
| jeep | 19,014 | 4.45 % |
| ram | 18,342 | 4.30 % |
| _(null)_ | 17,646 | 4.13 % |
| gmc | 16,785 | 3.93 % |
| bmw | 14,699 | 3.44 % |
| dodge | 13,707 | 3.21 % |
| mercedes-benz | 11,817 | 2.77 % |
| hyundai | 10,338 | 2.42 % |
| subaru | 9,495 | 2.22 % |
| volkswagen | 9,345 | 2.19 % |
| _(other 28 values)_ | 85,105 | 19.94 % |

### `condition`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| _(null)_ | 174,104 | 40.79 % |
| good | 121,456 | 28.45 % |
| excellent | 101,467 | 23.77 % |
| like new | 21,178 | 4.96 % |
| fair | 6,769 | 1.59 % |
| new | 1,305 | 0.31 % |
| salvage | 601 | 0.14 % |

### `fuel`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| gas | 356,209 | 83.44 % |
| other | 30,728 | 7.20 % |
| diesel | 30,062 | 7.04 % |
| hybrid | 5,170 | 1.21 % |
| _(null)_ | 3,013 | 0.71 % |
| electric | 1,698 | 0.40 % |

### `title_status`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| clean | 405,117 | 94.90 % |
| _(null)_ | 8,242 | 1.93 % |
| rebuilt | 7,219 | 1.69 % |
| salvage | 3,868 | 0.91 % |
| lien | 1,422 | 0.33 % |
| missing | 814 | 0.19 % |
| parts only | 198 | 0.05 % |

### `transmission`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| automatic | 336,524 | 78.83 % |
| other | 62,682 | 14.68 % |
| manual | 25,118 | 5.88 % |
| _(null)_ | 2,556 | 0.60 % |

### `drive`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| 4wd | 131,904 | 30.90 % |
| _(null)_ | 130,567 | 30.59 % |
| fwd | 105,517 | 24.72 % |
| rwd | 58,892 | 13.80 % |

### `type`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| _(null)_ | 92,858 | 21.75 % |
| sedan | 87,056 | 20.39 % |
| SUV | 77,284 | 18.10 % |
| pickup | 43,510 | 10.19 % |
| truck | 35,279 | 8.26 % |
| other | 22,110 | 5.18 % |
| coupe | 19,204 | 4.50 % |
| hatchback | 16,598 | 3.89 % |
| wagon | 10,751 | 2.52 % |
| van | 8,548 | 2.00 % |
| convertible | 7,731 | 1.81 % |
| mini-van | 4,825 | 1.13 % |
| offroad | 609 | 0.14 % |
| bus | 517 | 0.12 % |

### `state`

| Value | Rows | % of rows |
| :--- | ---: | ---: |
| ca | 50,614 | 11.86 % |
| fl | 28,511 | 6.68 % |
| tx | 22,945 | 5.38 % |
| ny | 19,386 | 4.54 % |
| oh | 17,696 | 4.15 % |
| or | 17,104 | 4.01 % |
| mi | 16,900 | 3.96 % |
| nc | 15,277 | 3.58 % |
| wa | 13,861 | 3.25 % |
| pa | 13,753 | 3.22 % |
| wi | 11,398 | 2.67 % |
| co | 11,088 | 2.60 % |
| tn | 11,066 | 2.59 % |
| va | 10,732 | 2.51 % |
| il | 10,387 | 2.43 % |
| _(other 36 values)_ | 156,162 | 36.58 % |

## Cutoff candidates

Counts at candidate cleaning thresholds; % is of all parsed rows. Ranges are inclusive and disjoint; `>` thresholds are cumulative (each includes the rows of the higher ones).

### `price`

| Candidate | Rows | % of rows |
| :--- | ---: | ---: |
| `price` = 0 | 32,895 | 7.71 % |
| `price` 1–99 | 3,327 | 0.78 % |
| `price` 100–499 | 5,872 | 1.38 % |
| `price` 500–999 | 4,221 | 0.99 % |
| `price` > 100,000 | 655 | 0.15 % |
| `price` > 200,000 | 124 | 0.03 % |
| `price` > 300,000 | 77 | 0.02 % |
| `price` > 1,000,000 | 53 | 0.01 % |

### `odometer`

| Candidate | Rows | % of rows |
| :--- | ---: | ---: |
| `odometer` = 0, `condition` = new | 8 | 0.00 % |
| `odometer` = 0, `condition` not new (other or null) | 1,957 | 0.46 % |
| `odometer` > 300,000 | 3,032 | 0.71 % |
| `odometer` > 500,000 | 1,386 | 0.32 % |
| `odometer` > 1,000,000 | 576 | 0.13 % |

### `year`

| Candidate | Rows | % of rows |
| :--- | ---: | ---: |
| `year` = 1900 | 12 | 0.00 % |
| `year` 1901–1919 | 26 | 0.01 % |
| `year` 1920–1949 | 1,175 | 0.28 % |
| `year` = posting year (local) + 1 | 133 | 0.03 % |
| `year` > posting year (local) + 1 | 0 | 0.00 % |

Posting year is the local year from the `posting_date` string. A model year of posting year + 1 is normal in the car market (next year's models go on sale the year before), so it is reported separately from later years. Rows with `year` or `posting_date` missing are counted in neither of those two rows.

### `type` after lowercasing

13 distinct raw values become 13 after lowercasing; 0 lowercased value(s) merge more than one raw spelling.

| Lowercased value | Raw spellings | Rows | % of rows |
| :--- | :--- | ---: | ---: |
| _(null)_ | — | 92,858 | 21.75 % |
| sedan | `sedan` | 87,056 | 20.39 % |
| suv | `SUV` | 77,284 | 18.10 % |
| pickup | `pickup` | 43,510 | 10.19 % |
| truck | `truck` | 35,279 | 8.26 % |
| other | `other` | 22,110 | 5.18 % |
| coupe | `coupe` | 19,204 | 4.50 % |
| hatchback | `hatchback` | 16,598 | 3.89 % |
| wagon | `wagon` | 10,751 | 2.52 % |
| van | `van` | 8,548 | 2.00 % |
| convertible | `convertible` | 7,731 | 1.81 % |
| mini-van | `mini-van` | 4,825 | 1.13 % |
| offroad | `offroad` | 609 | 0.14 % |
| bus | `bus` | 517 | 0.12 % |
