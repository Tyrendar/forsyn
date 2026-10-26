# Data sources: access, terms and reliability

Forsyn is a **personal, single-user research tool**. It does not redistribute data. Every source
below is used through public endpoints for personal research; **check each provider's current
terms yourself before any other use** (sharing screenshots of data, publishing, commercial use).
The notes record what was observed while building Forsyn (October 2026, from Iran, mostly without
a VPN). They are not legal advice and may change.

| Source | Used for | Access | Terms / status | Observed reliability | How Forsyn labels it |
|---|---|---|---|---|---|
| KuCoin, Bitget, Gate (via CCXT) | Crypto spot & perpetual bars | Public REST, no key | Exchange terms of use apply to market data. CCXT itself is MIT-licensed. | KuCoin reachable without VPN (2.5–3.3 s). Kraken, OKX, Bybit, Binance and Coinbase were blocked (403 or network) without VPN. | Real venue data; freshness checked per bar |
| TSETMC (`cdn.tsetmc.com`) | TSE / IFB daily bars, instruments, corporate actions, index calendar | Public JSON, no key | Public market site; terms not published for API use. Personal research only. | Reachable without VPN. **The adjustment list is incomplete** (missed 5 of Foolad's capital increases), so adjustments are inferred from reference prices instead. Prices are in **rials**. | Real exchange data; adjusted vs raw shown; limit-queue sessions flagged |
| Codal (`search.codal.ir`) | Official company filings (titles and links) | Public JSON, no key | Official disclosure system; content belongs to the issuers and Codal. | Reachable without VPN. Direct PDF links failed (HTTP 400), so the page link is used. Links are restricted to https on codal.ir. | Official filings; titles only (no statement parsing) |
| Yahoo Finance chart API | International stocks/ETFs, FX, metal futures | **Unofficial**, keyless | No official public API; personal use only, may change or stop without notice. | Reachable without VPN. Data may be delayed. | "Unofficial / possibly delayed" warning; risk gate warns |
| TGJU (`tgju.org`) | Free-market USD/IRR, Iranian gold coins and gold | **Unofficial** website data | Personal use; check the site's terms before any reuse. | Reachable without VPN. **Reference quotes, not executable prices.** | Reference quote; the risk gate vetoes trading it; no shorting |
| TSETMC option market watch (`Instrument/GetInstrumentOptionMarketWatch/0` and `/1`) | TSE/IFB option contracts: underlying, strike, expiry, contract size; best bid/ask with sizes, last, close, volume, open interest | Public JSON, no key | As TSETMC above. | Reachable without VPN (2026-10-25): 1,470 rows, 1,580 unique contracts; the two sections overlap. **No quote timestamp per row** and no exercise/settlement terms. | Snapshot at retrieval time (`ts_basis`); exercise style from a secondary source, unverified; settlement unknown |
| TSETMC instrument info (`Instrument/GetInstrumentInfo/{insCode}`) | Today's daily price band (`staticThreshold`: psGelStaMin/Max) of a stock or option | Public JSON, no key | As TSETMC above. | Reachable (2026-10-25): وبملت 1,434-1,522 (about ±3%); its options 1-100,000 IRR. No order-size limits published. | Fetched on request for strategy checks; today only, not stored |
| TSETMC treasury bills (اخزا, paper type 5) | IRR zero-rate curve | Public JSON, no key | As TSETMC above. | 17 bills listed, 15 usable (2026-10-25). Maturity only in the official names (Latin and Persian must agree). | Market-implied curve `IRR-TBILL`, face 1,000,000 IRR convention |
| FRED (`fred.stlouisfed.org/graph/fredgraph.csv`) | USD constant-maturity Treasury yields (1M-10Y) | Public CSV, no key | US government data, public domain; FRED terms apply. | Reachable without VPN; last observation 2026-10-22 (published with a lag). | Proxy curve `USD-CMT`: par yields used as zero rates |
| Deribit public API | Crypto options (BTC/ETH chains, IV, DVOL) | Public REST, no key | Exchange terms apply. | **HTTP 403 from this network** (2026-10-25). | Not used: crypto options blocked until `FORSYN_MARKETDATA_PROXY` is set |
| KuCoin Futures REST (`api-futures.kucoin.com/api/v1`: `contract/funding-rates`, `contracts/{symbol}`, `kline/query`) | Settled funding rates; contract detail (mark, index, open interest, multiplier, funding caps); daily perpetual bars | Public REST, no key | Exchange terms apply. | Reachable (2026-10-25): 100 settlements per call, newest first; BTC and ETH 365 days in about 14 s. No open-interest history is published. Some reads time out; one retry is made. CCXT's market load (full contract list) times out here, so these are called directly. | Funding stored per settlement (`funding_rates`); open interest only from snapshots stored from now on |
| KuCoin spot REST (`api.kucoin.com/api/v1/market/candles`) | Daily spot candles (time, open, **close, high, low**, volume) | Public REST, no key | Exchange terms apply. | Reachable; used for the spot side of the perpetual basis (CCXT's currency list times out). | Closed daily bars only |
| Yahoo options (`v7/finance/options`) | US listed options | **Unofficial**, needs a cookie + crumb | Personal use only. | HTTP 401 without a crumb. | Not used |
| LLM providers (Z.ai, Mistral, Gemini, Groq, …) | AI analyst reports and the investment board | API keys in `.env` | Free tiers may use prompts for training (accepted by the user). Paid use is opt-in only. Details per provider on the AI providers page. | Z.ai GLM Flash reachable without VPN, but slow (2–7 min per analysis) and sometimes overloaded (HTTP 429). Groq, OpenRouter, NVIDIA and Cerebras returned 403 without VPN. | Every report records its provider, model and prompt version |

Evaluated but not integrated: Stooq (bot check), Frankfurter/ECB (reachable, not needed yet), Twelve
Data / Alpha Vantage / FRED (need keys), Nobitex history (403).

## Rules Forsyn applies to all sources

- Never fabricate data. Gaps stay gaps: no interpolation, and missing items are listed.
- Every bar records its source and retrieval time. Freshness is computed against the market
  calendar.
- Real, cached, delayed, reference and simulated data are labelled distinctly in the API and UI.
- Requests are rate-limited per source, with timeouts. Failures are classified (unreachable,
  rate limited, bad request, provider error) and never retried in a tight loop.
