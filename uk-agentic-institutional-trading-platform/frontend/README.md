# UK Trading Terminal (Frontend)

Web terminal for the **offline paper-trading platform**. Everything it shows comes from the local
simulation API and is **synthetic**. There is no live mode, no broker connection and no real money;
the shell says so on every screen ("OFFLINE SIMULATION — synthetic data").

Stack: Vite, React 18, TypeScript (strict), react-router. No component library and no chart library:
hand-written CSS (`src/styles.css`) and small HTML/SVG chart components (`src/components/Charts.tsx`).

## Run

Start the API (from the repository root; any throwaway database path works):

```sh
UKT_DATABASE_URL="sqlite:////private/tmp/ukt-dev.sqlite3" \
  .venv/bin/python -m uvicorn uk_trading.api.main:app --host 127.0.0.1 --port 8031
```

Then the terminal:

```sh
cd frontend
npm install
npm run dev          # http://127.0.0.1:5173, proxies /v1 to http://127.0.0.1:8031
```

- `VITE_API_TARGET=http://127.0.0.1:9000 npm run dev` points the `/v1` proxy at another API address
  (the same variable is honoured by `npm run preview`).
- `npm run build` type-checks and writes the static bundle to `frontend/dist`.
  `npm run preview` serves that bundle on 127.0.0.1:5173 with the same proxy.
- The bundle calls the API on its own origin under `/v1`. If you host `dist` elsewhere, put the API
  behind the same origin.

Sign-in is development-only: pick one of the fictional identities from `GET /v1/dev/identities`.
`agent.copilot` is listed but disabled because it has no `read` permission on the API. The identity
can be switched from the top bar at any time. The server enforces permissions; the terminal hides
or disables controls a role lacks and still renders a server 403 as a refusal.

## Checks

```sh
npm run typecheck    # tsc --noEmit (strict)
npm run lint         # eslint flat config: typescript-eslint, react-hooks, jsx-a11y; zero warnings allowed
npm test             # vitest (jsdom) component tests + the contract test (node)
npm run build        # static bundle in dist/
npm run e2e          # Playwright: real backend on a fresh temp database + vite preview
```

- **Component tests** (`src/test/*.test.tsx`) run against a mocked `fetch` (`src/test/mockFetch.ts`)
  that answers with payloads captured from the running backend (`src/test/fixtures/*.json`). The one
  exception is a surveillance case, built to `contracts/schemas/SurveillanceCase.schema.json`,
  because the capture database had no case.
- **Contract test** (`src/contracts/contracts.test.ts`) validates `contracts/examples/valid/*.json`
  against `contracts/schemas/<contract>.schema.json` with Ajv (2020-12, ajv-formats) and requires
  every `contracts/examples/invalid/*.json` with `"layer": "schema"` to fail. `"layer": "semantic"`
  examples are enforced by the backend only; the test just parses them.
- **e2e** (`e2e/golden.spec.ts`): `npx playwright install chromium` once. The config starts the API
  on port 8041 with a new SQLite file under the OS temp directory (deleted on shutdown) and the
  built bundle on port 4173, so a running dev setup is not touched. `E2E_API_PORT`, `E2E_WEB_PORT`
  and `E2E_PYTHON` override the defaults.

## Module Map

| # | Route | Module | API |
|---|-------|--------|-----|
| 1 | `/market` | Market Overview | `/v1/market/snapshots/current`, `/v1/market/instruments?q=`, `/v1/desks/market` |
| 2 | `/trading` | Trading Terminal (blotter, order drawer, ticket) | `/v1/orders`, `/v1/orders/{id}`, `…/cancel`, `…/reconcile`, `POST /v1/portfolios/{id}/rebalance-proposals`, `/v1/audit/events?object_id=` |
| 3 | `/copilot` | AI Copilot | `/v1/workflows` (list, start), `/v1/workflows/{id}` |
| 4 | `/strategy-lab` | Strategy Lab | `/v1/research/kinds`, `/v1/research/runs` (start, poll), `/v1/desks/strategy-lab` |
| 5 | `/portfolio` | Portfolio Manager | `/v1/portfolios`, `/v1/portfolios/{id}`, latest `/v1/workflows/{id}` |
| 6 | `/options` | Options Analytics | `/v1/desks/options` |
| 7 | `/fixed-income` | Fixed Income Desk | `/v1/desks/fixed-income` |
| 8 | `/fx` | FX Trading Desk | `/v1/desks/fx` |
| 9 | `/commodities` | Commodities Desk | `/v1/desks/commodities` |
| 10 | `/execution` | Execution Analytics | `/v1/execution/route-comparison`, `/v1/tca/reports`, `/v1/tca/reports/{id}` |
| 11 | `/risk` | Risk Dashboard | `/v1/risk/reports/current?portfolio_id=` |
| 12 | `/compliance`, `/compliance/proposals/:id` | Compliance Centre, proposal review | `/v1/proposals`, `/v1/proposals/{id}`, `POST …/approvals`, `/v1/controls`, `POST /v1/controls/kill-switch` |
| 13 | `/surveillance` | Market Surveillance | `/v1/surveillance/cases`, `POST …/reviews` |
| 14 | `/brokers` | Broker Management | `/v1/brokers`, `/v1/capabilities` |
| – | `/audit`, `/audit/evidence/:workflowId` | Audit Trail, evidence package | `/v1/audit/events`, `/v1/audit/verify`, `/v1/workflows/{id}/evidence-package` |

The shell (`src/components/Shell.tsx`) polls `/v1/health` for the scenario clock, kill-switch state
and backend status.

## Source Layout

```
src/api/         fetch wrapper (ApiError for every failure mode) and wire types
src/auth/        dev session context and permission names
src/lib/         format.ts (the one number / money / time formatter), useApi / useMutation, announcer
src/components/  shell, table, dialog (focus trap), generic API-object renderer, charts, states
src/modules/     one file per module (the four desks share Desks.tsx)
src/test/        fixtures, fetch mock, component tests
src/contracts/   contract test
e2e/             Playwright spec and the backend launcher
```

## Conventions

- **Numbers.** Decimals are strings on the wire and stay strings. `src/lib/format.ts` rounds and
  groups them on the digits (BigInt, half away from zero); nothing is parsed to a float for display.
  JSON numbers the API sends (ratios, Greeks) are formatted with the precision they have. Bar
  lengths are the only place a float view of a decimal is used.
- **Units.** Prices carry their quote unit (`10,412.00 GBX`), money its ISO currency
  (`GBP 1,582,624.00`). GBX is pence; GBX-quoted lines settle in GBP and both are shown.
- **Time.** London wall time with an explicit GMT/BST label. "Scenario clock" is the simulated
  clock from the API; "fetched … (browser clock)" is the only wall-clock time on screen.
- **Derived figures.** A few subtotals (cash total, positions total, currency allocation) are
  exact decimal sums of API values and are labelled "computed in the UI". Everything else is
  printed as sent.
- **Heterogeneous engine results** (strategy runs, cost models, attribution) are rendered by a
  generic, faithful renderer (`DataTree`) beside the curated headline figures, so no field is
  hidden and none is invented.
- **Accessibility.** Landmarks and a skip link, visible focus, tables in keyboard-scrollable
  regions with real buttons/links for row actions, dialogs with focus trap + Escape + focus
  restore, one polite live region plus in-place `role="status"` / `role="alert"`, labelled inputs,
  status badges that always pair a glyph and a word with colour, `prefers-reduced-motion` honoured.

## Known Limitations

- **Surveillance** was built against the schema and an empty list: the golden scenario raises no
  case and the API has no way to create one, so the case list / detail / review form are covered by
  a component test with a schema-shaped case, not by a captured payload or the e2e run.
- **Rejected orders.** A `REJECTED` order has no execution report and no reason on `/v1/orders/{id}`;
  the drawer reads the reason from the order's audit events instead.
- **Identities on the second account** (`demo.trader2`, `demo.approver2`) have no portfolio. Risk
  and Portfolio show an empty state; the FX desk shows the API's HTTP 500 as an error state.
- **Copilot default request.** The API does not expose a scenario's default request text, so the
  golden request is repeated in `src/modules/Copilot.tsx` as a prefill.
- **Workflow summary.** `summary.headline` is written when research finishes and is not updated
  later; the terminal labels it as such and shows the live state next to it.
- **Blotter refresh** is bounded polling (every 5 s, 120 polls, pausable, skipped while the tab is
  hidden); there is no push channel.
- **Pagination.** Lists request one page (`limit` 50–200). The audit view pages forward with
  `after`; other lists do not page yet.
- **Dark theme only**, tuned for desktop widths; below 760 px the navigation stacks above the page.
- Contrast was chosen for WCAG AA and the chart palette checked with a colour-vision validator, but
  no automated accessibility audit (axe) or screen-reader pass has been run.

## Addendum: Surveillance Demonstration

Market Surveillance has a reviewer-only control, "Replay synthetic self-match scenario (dev)", which calls
`POST /v1/dev/surveillance/replay-synthetic`. It feeds four clearly synthetic order events to the detectors and
opens one review case; replaying opens none. It touches no order, ledger or limit state. Screenshots in
`../docs/screenshots/` are produced by `e2e/capture-screenshots.mjs` against a running stack on a fresh database.
