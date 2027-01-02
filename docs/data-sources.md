# Where the values in `data/` may come from

Every number the solver or the window uses as a default (bands, materials, stackups, fab limits, tolerances, antenna
rules, card limits, colours) lives in a file under `data/`, each value with its `source` (CLAUDE.md, "Constraints").
This page says which sources are allowed, so that the repository stays redistributable under MIT and every value can be
checked by anyone. The user decided this rule on 2027-01-01, after a review of every data file.

## The rule

1. **Facts, cited, not copies.** `data/` holds individual facts: a value, a limit, a range, each with a citation a
   reader can follow (document, edition or date, section, table or page). Facts are not protected by copyright; the
   way a document arranges them can be. So we take the few values we need, written in our own structure, never a
   whole table or a table's arrangement.
2. **Never a maker's files or pictures.** No downloaded data files (S-parameter or permeability files, spreadsheets,
   libraries), no curves digitized from a plot, no plots or drawings, from any maker, even where they are free to
   download. Their terms usually forbid redistribution, and a digitized curve copies the plot.
3. **Check the terms of the document.** A source whose terms forbid reproduction (a confidential notice, a datasheet
   that says "no reproduction without permission") is not used for more than the single facts it is cited for, and
   not at all when the notice covers those facts too (a design guide marked confidential). When in doubt, leave the
   value out and say what the user should enter.
4. **Prefer primary and public sources.** Regulations and standards bodies for radio bands, a fab's own published
   capabilities page for fab limits, a peer-reviewed paper (with a verified DOI) for physics. Mark a value the source
   does not state as `assumed` (fab profiles) or `unverified` (radio profiles) rather than guess.
5. **Values the user provides stay the user's.** Where published values are not redistributable or not reliable
   enough to ship (for example ferrite permeability, decided 2027-01-01), the program takes them from the user
   (command line or window), saves them in the user's sidecar or settings files, and ships none.
6. **Licensed data carries its licence.** Data we do redistribute under a licence (the colour maps, CC0) names the
   licence in the file and is credited in `CREDITS.md`.

## How each file records its sources

| File | What it holds | Where the source is |
|---|---|---|
| `radio_profiles.json` | bands, channels, meshing rules | a `source` per profile, a verified/unverified status, a `read_date` |
| `fab_profiles.json` | stackups, materials, fab limits | a `source` per value or material; unstated values in the layer's `assumed` list |
| `antenna_rules.json` | keepout and ground rules for antenna parts | a `source` per rule, with its status |
| `part_tolerances.json` | part tolerances used by the checks | a `source` per entry, one fact each |
| `card_guard.json` | GPU card power and temperature limits | a `source` per limit |
| `ui_defaults.json` | field colours per theme | our own choice, with its `source` note |
| `colormaps.json` | sequential colour maps | the upstream source and its licence (CC0) |

## When adding or changing a value

Cite it as above, check the document's terms, and put only the facts needed. A review that finds a value failing this
rule replaces it with a cited fact, or removes it and asks the user for it; the old value stays in git history only.
