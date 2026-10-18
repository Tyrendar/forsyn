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
