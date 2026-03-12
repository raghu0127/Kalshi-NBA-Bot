"use client"

import { useEffect, useRef, useState, useCallback } from "react"
import { useSocket } from "@/lib/useSocket"
import {
  getStatus,
  getMarkets,
  getHistory,
  startBot,
  stopBot,
  addTickers,
  type BotState,
  type Market,
  type Position,
  type Trade,
} from "@/lib/api"

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function fmtDollars(cents: number | null): string {
  if (cents === null) return "—"
  return `$${(cents / 100).toFixed(2)}`
}

function fmtPrice(p: number | null): string {
  if (p === null) return "—"
  return `${p}¢`
}

function fmtProfit(p: number | null): string {
  if (p === null) return "—"
  const sign = p >= 0 ? "+" : ""
  return `${sign}$${p.toFixed(2)}`
}

function fmtDate(iso: string): string {
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    })
  } catch {
    return iso
  }
}

const NBA_TEAMS: Record<string, string> = {
  ATL: "Atlanta", BOS: "Boston", BKN: "Brooklyn", CHA: "Charlotte",
  CHI: "Chicago", CLE: "Cleveland", DAL: "Dallas", DEN: "Denver",
  DET: "Detroit", GSW: "Golden State", HOU: "Houston", IND: "Indiana",
  LAC: "LA Clippers", LAL: "LA Lakers", MEM: "Memphis", MIA: "Miami",
  MIL: "Milwaukee", MIN: "Minnesota", NOP: "New Orleans", NYK: "New York",
  OKC: "Oklahoma City", ORL: "Orlando", PHI: "Philadelphia", PHX: "Phoenix",
  POR: "Portland", SAC: "Sacramento", SAS: "San Antonio", TOR: "Toronto",
  UTA: "Utah", WAS: "Washington",
}

function teamName(code: string): string {
  return NBA_TEAMS[code] ?? code
}

/** Extract "Team A vs Team B" from a ticker segment like "26MAR10CHAPOR" */
function parseTeamsFromSlug(slug: string): string | null {
  const m = slug.match(/^\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{1,2}([A-Z]{6,})$/)
  if (!m) return null
  const t1 = m[1].slice(0, 3)
  const t2 = m[1].slice(3, 6)
  if (!t1 || !t2) return null
  return `${teamName(t1)} vs ${teamName(t2)}`
}

/**
 * Shorten a ticker to a readable game label.
 * Handles formats:
 *   "26MAR10CHAPOR-CHA"           → "Charlotte vs Portland"
 *   "KXNBAGAME-26MAR10CHAPOR-CHA" → "Charlotte vs Portland"
 *   "KXNBAGAME-NYK-LAC-20260310"  → "New York vs LA Clippers"
 */
function shortTicker(ticker: string): string {
  const parts = ticker.split("-")

  // 2-part: 26MAR10CHAPOR-CHA
  if (parts.length === 2) {
    return parseTeamsFromSlug(parts[0]) ?? ticker
  }

  // 3+ parts: KXNBAGAME-26MAR10CHAPOR-CHA or KXNBAGAME-NYK-LAC-...
  if (parts.length >= 3) {
    return parseTeamsFromSlug(parts[1]) ?? `${teamName(parts[1])} vs ${teamName(parts[2])}`
  }

  return ticker
}

// ---------------------------------------------------------------------------
// State badge
// ---------------------------------------------------------------------------

const STATE_STYLES: Record<BotState, string> = {
  watching: "bg-zinc-700 text-zinc-300",
  leg1_placed: "bg-yellow-900 text-yellow-300",
  leg1_filled: "bg-blue-900 text-blue-300",
  leg2_placed: "bg-orange-900 text-orange-300",
  complete: "bg-emerald-900 text-emerald-300",
  cancelled: "bg-red-900 text-red-300",
}

function StateBadge({ state }: { state: BotState }) {
  return (
    <span
      className={`inline-block px-2 py-0.5 rounded text-xs font-semibold capitalize ${STATE_STYLES[state] ?? "bg-zinc-700 text-zinc-300"}`}
    >
      {state.replace(/_/g, " ")}
    </span>
  )
}

// ---------------------------------------------------------------------------
// Position card
// ---------------------------------------------------------------------------

interface PositionCardProps {
  pos: Position
  config: { wager_per_game: number; target_roi: number; leg1_max_price: number } | null
}

function PositionCard({ pos, config }: PositionCardProps) {
  // Last segment of the ticker is the team being bet on (e.g. "CHA" from "26MAR10CHAPOR-CHA")
  const tickerParts = pos.ticker.split("-")
  const betTeamCode = tickerParts[tickerParts.length - 1]
  const betTeam = teamName(betTeamCode)
  const gameName = shortTicker(pos.ticker)

  const leg1Filled = ["leg1_filled", "leg2_placed", "complete", "cancelled"].includes(pos.state)
  const leg2Active = ["leg2_placed", "complete"].includes(pos.state)

  return (
    <div className="bg-zinc-900 rounded-xl border border-zinc-800 p-4 flex flex-col gap-3">
      {/* Header */}
      <div className="flex items-start justify-between gap-2">
        <span className="font-semibold text-white text-sm leading-tight">{gameName}</span>
        <StateBadge state={pos.state} />
      </div>

      {/* Bet target */}
      <div className="text-xs text-zinc-500">
        Betting <span className="text-white font-medium">{betTeam} wins</span>
      </div>

      {/* Watching state */}
      {pos.state === "watching" && (
        <div className="text-sm text-zinc-500 italic">
          Watching for Yes entry{config ? ` ≤ ${config.leg1_max_price}¢` : "…"}
        </div>
      )}

      {/* Leg breakdown */}
      {pos.state !== "watching" && (
        <div className="flex flex-col gap-1.5 text-sm">
          {/* Leg 1 — YES */}
          <div className="flex items-center justify-between">
            <span className="text-zinc-500">{leg1Filled ? "✓ Yes filled" : "Buying Yes"}</span>
            <span className="text-yellow-400 font-medium">
              {pos.leg1_price !== null
                ? <>{pos.leg1_price}¢ <span className="text-zinc-500 font-normal text-xs">({pos.leg1_price}% implied)</span></>
                : "—"}
            </span>
          </div>

          {/* Leg 1 filled, waiting for leg 2 */}
          {pos.state === "leg1_filled" && (
            <div className="text-xs text-zinc-500 italic">Watching for No entry…</div>
          )}

          {/* Leg 2 — NO */}
          {leg2Active && (
            <div className="flex items-center justify-between">
              <span className="text-zinc-500">{pos.state === "complete" ? "✓ No filled" : "Buying No"}</span>
              <span className="text-blue-400 font-medium">
                {pos.leg2_price !== null
                  ? <>{pos.leg2_price}¢ <span className="text-zinc-500 font-normal text-xs">({pos.leg2_price}% implied)</span></>
                  : "—"}
              </span>
            </div>
          )}
        </div>
      )}

      {/* Stats footer */}
      {pos.state !== "watching" && (
        <div className="border-t border-zinc-800 pt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
          <span className="text-zinc-500">Contracts</span>
          <span className="text-right text-zinc-300">{pos.contracts ?? "—"}</span>

          <span className="text-zinc-500">Entered</span>
          <span className="text-right text-zinc-300">
            {pos.cost_dollars != null ? `$${pos.cost_dollars.toFixed(2)}` : "—"}
          </span>

          {pos.projected_profit != null && (
            <>
              <span className="text-zinc-500">Proj. profit</span>
              <span className={`text-right font-semibold ${pos.projected_profit >= 0 ? "text-emerald-400" : "text-red-400"}`}>
                {fmtProfit(pos.projected_profit)}
              </span>
            </>
          )}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Stats bar
// ---------------------------------------------------------------------------

function StatsBar({ trades }: { trades: Trade[] }) {
  if (trades.length === 0) return null

  const totalProfit = trades.reduce((s, t) => s + t.profit, 0)
  const totalWagered = trades.reduce((s, t) => s + t.cost, 0)
  const avgRoi = trades.reduce((s, t) => s + t.roi_pct, 0) / trades.length
  const wins = trades.filter((t) => t.profit > 0).length
  const winRate = (wins / trades.length) * 100

  const stats: { label: string; value: string; color?: string }[] = [
    {
      label: "Total Profit",
      value: `${totalProfit >= 0 ? "+" : ""}$${totalProfit.toFixed(2)}`,
      color: totalProfit >= 0 ? "text-emerald-400" : "text-red-400",
    },
    {
      label: "Avg ROI",
      value: `${avgRoi >= 0 ? "+" : ""}${avgRoi.toFixed(1)}%`,
      color: avgRoi >= 0 ? "text-emerald-400" : "text-red-400",
    },
    {
      label: "Win Rate",
      value: `${winRate.toFixed(0)}%`,
      color: winRate >= 50 ? "text-emerald-400" : "text-yellow-400",
    },
    {
      label: "Total Wagered",
      value: `$${totalWagered.toFixed(2)}`,
    },
    {
      label: "Trades",
      value: String(trades.length),
    },
  ]

  return (
    <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
      {stats.map((s) => (
        <div key={s.label} className="bg-zinc-900 rounded-xl border border-zinc-800 px-4 py-3 flex flex-col gap-0.5">
          <span className="text-xs text-zinc-500 uppercase tracking-wider">{s.label}</span>
          <span className={`text-lg font-semibold ${s.color ?? "text-white"}`}>{s.value}</span>
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Trade history table
// ---------------------------------------------------------------------------

function TradeHistory({ trades }: { trades: Trade[] }) {
  if (trades.length === 0) {
    return (
      <div className="text-center text-zinc-500 py-10 text-sm">
        No completed trades yet
      </div>
    )
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-zinc-500 border-b border-zinc-800 text-left">
            <th className="pb-2 pr-4 font-medium">Game</th>
            <th className="pb-2 pr-4 font-medium">Leg 1</th>
            <th className="pb-2 pr-4 font-medium">Leg 2</th>
            <th className="pb-2 pr-4 font-medium">Contracts</th>
            <th className="pb-2 pr-4 font-medium">Cost</th>
            <th className="pb-2 pr-4 font-medium">Profit</th>
            <th className="pb-2 pr-4 font-medium">ROI%</th>
            <th className="pb-2 font-medium">Date</th>
          </tr>
        </thead>
        <tbody>
          {trades.map((t) => (
            <tr key={t.id} className="border-b border-zinc-800/50 hover:bg-zinc-900/50 transition-colors">
              <td className="py-2 pr-4 font-medium text-white">{shortTicker(t.ticker)}</td>
              <td className="py-2 pr-4 text-yellow-400">{fmtPrice(t.leg1_price)}</td>
              <td className="py-2 pr-4 text-blue-400">{fmtPrice(t.leg2_price)}</td>
              <td className="py-2 pr-4">{t.contracts}</td>
              <td className="py-2 pr-4">${t.cost.toFixed(2)}</td>
              <td className={`py-2 pr-4 font-semibold ${t.profit >= 0 ? "text-emerald-400" : "text-red-400"}`}>
                {fmtProfit(t.profit)}
              </td>
              <td className={`py-2 pr-4 ${t.roi_pct >= 0 ? "text-emerald-400" : "text-red-400"}`}>
                {t.roi_pct.toFixed(1)}%
              </td>
              <td className="py-2 text-zinc-400">{fmtDate(t.completed_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Config panel
// ---------------------------------------------------------------------------

const ROI_OPTIONS = [
  { label: "5%", value: 0.05 },
  { label: "15%", value: 0.15 },
  { label: "25%", value: 0.25 },
  { label: "50%", value: 0.50 },
]

interface ConfigPanelProps {
  markets: Market[]
  marketsLoading: boolean
  onStart: (wager: number, roi: number, tickers: string[], leg1Max: number) => Promise<void>
  starting: boolean
}

function ConfigPanel({ markets, marketsLoading, onStart, starting }: ConfigPanelProps) {
  const [wager, setWager] = useState(5)
  const [roi, setRoi] = useState(0.05)
  const [customRoi, setCustomRoi] = useState("")
  const [useCustomRoi, setUseCustomRoi] = useState(false)
  const [leg1Max, setLeg1Max] = useState(40)
  const [selectedTickers, setSelectedTickers] = useState<Set<string>>(new Set())

  function toggleTicker(ticker: string) {
    setSelectedTickers((prev) => {
      const next = new Set(prev)
      if (next.has(ticker)) {
        next.delete(ticker)
      } else {
        next.add(ticker)
      }
      return next
    })
  }

  function selectAll() {
    setSelectedTickers(new Set(markets.map((m) => m.ticker)))
  }

  function selectNone() {
    setSelectedTickers(new Set())
  }

  function handleRoiSelect(e: React.ChangeEvent<HTMLSelectElement>) {
    if (e.target.value === "custom") {
      setUseCustomRoi(true)
    } else {
      setUseCustomRoi(false)
      setRoi(Number(e.target.value))
    }
  }

  function resolvedRoi(): number {
    if (useCustomRoi) {
      const v = parseFloat(customRoi)
      return isNaN(v) ? 0 : v / 100
    }
    return roi
  }

  async function handleStart() {
    await onStart(wager, resolvedRoi(), Array.from(selectedTickers), leg1Max)
  }

  const canStart = selectedTickers.size > 0 && !starting

  return (
    <div className="bg-zinc-900 rounded-xl border border-zinc-800 p-6 flex flex-col gap-6">
      <h2 className="text-lg font-semibold text-white">Bot Configuration</h2>

      {/* Parameters */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div className="flex flex-col gap-1">
          <label className="text-xs text-zinc-400 uppercase tracking-wider">Wager per Game ($)</label>
          <input
            type="number"
            min={1}
            max={1000}
            value={wager}
            onChange={(e) => setWager(Number(e.target.value))}
            className="bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-emerald-500 transition-colors"
          />
        </div>

        <div className="flex flex-col gap-1">
          <label className="text-xs text-zinc-400 uppercase tracking-wider">ROI Target</label>
          <select
            onChange={handleRoiSelect}
            defaultValue="0.05"
            className="bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-emerald-500 transition-colors"
          >
            {ROI_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
            <option value="custom">Custom</option>
          </select>
          {useCustomRoi && (
            <input
              type="number"
              min={1}
              max={500}
              placeholder="e.g. 30"
              value={customRoi}
              onChange={(e) => setCustomRoi(e.target.value)}
              className="mt-1 bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-emerald-500 transition-colors"
            />
          )}
        </div>

        <div className="flex flex-col gap-1">
          <label className="text-xs text-zinc-400 uppercase tracking-wider">Max Entry Price (¢)</label>
          <input
            type="number"
            min={1}
            max={99}
            value={leg1Max}
            onChange={(e) => setLeg1Max(Number(e.target.value))}
            className="bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-emerald-500 transition-colors"
          />
        </div>
      </div>

      {/* Markets */}
      <div className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <label className="text-xs text-zinc-400 uppercase tracking-wider">Select Games</label>
          {markets.length > 0 && (
            <div className="flex gap-3 text-xs">
              <button onClick={selectAll} className="text-emerald-400 hover:text-emerald-300 transition-colors">
                Select all
              </button>
              <button onClick={selectNone} className="text-zinc-400 hover:text-zinc-300 transition-colors">
                Clear
              </button>
            </div>
          )}
        </div>

        {marketsLoading ? (
          <div className="flex items-center gap-2 text-zinc-500 text-sm py-4">
            <div className="w-4 h-4 border-2 border-zinc-600 border-t-emerald-400 rounded-full animate-spin" />
            Loading markets…
          </div>
        ) : markets.length === 0 ? (
          <p className="text-zinc-500 text-sm py-4">No active markets available.</p>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-72 overflow-y-auto pr-1">
            {markets.map((m) => (
              <label
                key={m.ticker}
                className={`flex items-start gap-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                  selectedTickers.has(m.ticker)
                    ? "border-emerald-600 bg-emerald-950/30"
                    : "border-zinc-800 bg-zinc-800/40 hover:border-zinc-600"
                }`}
              >
                <input
                  type="checkbox"
                  checked={selectedTickers.has(m.ticker)}
                  onChange={() => toggleTicker(m.ticker)}
                  className="mt-0.5 accent-emerald-500"
                />
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-medium text-white truncate">{m.title || shortTicker(m.ticker)}</div>
                  <div className="text-xs text-zinc-500 mt-0.5">
                    <span className="text-zinc-400">{m.ticker}</span>
                    {m.yes_ask !== null && (
                      <span className="ml-2">
                        Yes <span className="text-yellow-400">{m.yes_ask}¢</span>
                      </span>
                    )}
                    {m.no_ask !== null && (
                      <span className="ml-2">
                        No <span className="text-blue-400">{m.no_ask}¢</span>
                      </span>
                    )}
                  </div>
                </div>
              </label>
            ))}
          </div>
        )}
      </div>

      <button
        onClick={handleStart}
        disabled={!canStart}
        className="self-start px-6 py-2.5 rounded-lg font-semibold text-sm transition-colors bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-40 disabled:cursor-not-allowed"
      >
        {starting ? "Starting…" : `Start Bot (${selectedTickers.size} game${selectedTickers.size !== 1 ? "s" : ""})`}
      </button>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Add games panel (hot-add while running)
// ---------------------------------------------------------------------------

interface AddGamesPanelProps {
  markets: Market[]
  marketsLoading: boolean
  watchedTickers: Set<string>
  onAdd: (tickers: string[]) => Promise<void>
  onBack: () => void
  adding: boolean
}

function AddGamesPanel({ markets, marketsLoading, watchedTickers, onAdd, onBack, adding }: AddGamesPanelProps) {
  const [selectedTickers, setSelectedTickers] = useState<Set<string>>(new Set())

  // Only show markets not already being watched
  const availableMarkets = markets.filter((m) => !watchedTickers.has(m.ticker))

  function toggleTicker(ticker: string) {
    setSelectedTickers((prev) => {
      const next = new Set(prev)
      if (next.has(ticker)) next.delete(ticker)
      else next.add(ticker)
      return next
    })
  }

  return (
    <div className="bg-zinc-900 rounded-xl border border-zinc-800 p-6 flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-white">Add Games</h2>
        <button
          onClick={onBack}
          className="text-sm text-zinc-400 hover:text-zinc-200 transition-colors"
        >
          Back to positions
        </button>
      </div>

      {marketsLoading ? (
        <div className="flex items-center gap-2 text-zinc-500 text-sm py-4">
          <div className="w-4 h-4 border-2 border-zinc-600 border-t-emerald-400 rounded-full animate-spin" />
          Loading markets...
        </div>
      ) : availableMarkets.length === 0 ? (
        <p className="text-zinc-500 text-sm py-4">No additional markets available.</p>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-72 overflow-y-auto pr-1">
          {availableMarkets.map((m) => (
            <label
              key={m.ticker}
              className={`flex items-start gap-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                selectedTickers.has(m.ticker)
                  ? "border-emerald-600 bg-emerald-950/30"
                  : "border-zinc-800 bg-zinc-800/40 hover:border-zinc-600"
              }`}
            >
              <input
                type="checkbox"
                checked={selectedTickers.has(m.ticker)}
                onChange={() => toggleTicker(m.ticker)}
                className="mt-0.5 accent-emerald-500"
              />
              <div className="flex-1 min-w-0">
                <div className="text-sm font-medium text-white truncate">{m.title || shortTicker(m.ticker)}</div>
                <div className="text-xs text-zinc-500 mt-0.5">
                  <span className="text-zinc-400">{m.ticker}</span>
                  {m.yes_ask !== null && (
                    <span className="ml-2">Yes <span className="text-yellow-400">{m.yes_ask}¢</span></span>
                  )}
                  {m.no_ask !== null && (
                    <span className="ml-2">No <span className="text-blue-400">{m.no_ask}¢</span></span>
                  )}
                </div>
              </div>
            </label>
          ))}
        </div>
      )}

      <button
        onClick={() => onAdd(Array.from(selectedTickers))}
        disabled={selectedTickers.size === 0 || adding}
        className="self-start px-6 py-2.5 rounded-lg font-semibold text-sm transition-colors bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-40 disabled:cursor-not-allowed"
      >
        {adding ? "Adding..." : `Add ${selectedTickers.size} game${selectedTickers.size !== 1 ? "s" : ""}`}
      </button>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Main page
// ---------------------------------------------------------------------------

export default function Dashboard() {
  const { snapshot, connected } = useSocket()

  const [balanceCents, setBalanceCents] = useState<number | null>(null)
  const [balanceDollars, setBalanceDollars] = useState<number | null>(null)
  const [sport, setSport] = useState<"nba" | "tennis">("nba")
  const [nbaMarkets, setNbaMarkets] = useState<Market[]>([])
  const [tennisMarkets, setTennisMarkets] = useState<Market[]>([])
  const [marketsLoading, setMarketsLoading] = useState(false)
  const [trades, setTrades] = useState<Trade[]>([])
  const [tradesLoading, setTradesLoading] = useState(false)
  const [starting, setStarting] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showConfig, setShowConfig] = useState(false)

  // Derived state
  const running = snapshot?.running ?? false
  const positions: Position[] = snapshot?.positions ?? []
  const markets = sport === "nba" ? nbaMarkets : tennisMarkets


  // -------------------------------------------------------------------------
  // Data fetching
  // -------------------------------------------------------------------------

  const fetchStatus = useCallback(async () => {
    try {
      const s = await getStatus()
      setBalanceCents(s.balance_cents)
      setBalanceDollars(s.balance_dollars)
    } catch {
      // non-fatal
    }
  }, [])

  const fetchMarkets = useCallback(async () => {
    setMarketsLoading(true)
    try {
      const [nba, tennis] = await Promise.all([getMarkets("nba"), getMarkets("tennis")])
      setNbaMarkets(nba.markets)
      setTennisMarkets(tennis.markets)
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load markets")
    } finally {
      setMarketsLoading(false)
    }
  }, [])

  const fetchHistory = useCallback(async () => {
    setTradesLoading(true)
    try {
      const data = await getHistory()
      setTrades(data.trades)
    } catch {
      // non-fatal
    } finally {
      setTradesLoading(false)
    }
  }, [])

  // Initial loads
  useEffect(() => {
    fetchStatus()
    fetchMarkets()
    fetchHistory()
  }, [fetchStatus, fetchMarkets, fetchHistory])

  // Balance polling every 30s
  const statusIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null)
  useEffect(() => {
    statusIntervalRef.current = setInterval(fetchStatus, 30_000)
    return () => {
      if (statusIntervalRef.current) clearInterval(statusIntervalRef.current)
    }
  }, [fetchStatus])

  // Re-fetch history and reset config view when bot transitions running → stopped
  const prevRunningRef = useRef(running)
  useEffect(() => {
    if (prevRunningRef.current && !running) {
      fetchHistory()
      setShowConfig(false)
    }
    prevRunningRef.current = running
  }, [running, fetchHistory])

  // -------------------------------------------------------------------------
  // Actions
  // -------------------------------------------------------------------------

  async function handleStart(wager: number, roi: number, tickers: string[], leg1Max: number) {
    setError(null)
    setStarting(true)
    try {
      await startBot(wager, roi, tickers, leg1Max)
      setShowConfig(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to start bot")
    } finally {
      setStarting(false)
    }
  }

  async function handleAddTickers(tickers: string[]) {
    setError(null)
    setStarting(true)
    try {
      await addTickers(tickers)
      setShowConfig(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to add games")
    } finally {
      setStarting(false)
    }
  }

  async function handleStop() {
    setError(null)
    setStopping(true)
    try {
      await stopBot()
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to stop bot")
    } finally {
      setStopping(false)
    }
  }

  // -------------------------------------------------------------------------
  // Balance display
  // -------------------------------------------------------------------------

  function balanceDisplay(): string {
    if (balanceDollars !== null) return `$${balanceDollars.toFixed(2)}`
    if (balanceCents !== null) return fmtDollars(balanceCents)
    return "—"
  }

  // -------------------------------------------------------------------------
  // Render
  // -------------------------------------------------------------------------

  return (
    <div className="min-h-screen flex flex-col">
      {/* Header */}
      <header className="sticky top-0 z-10 border-b border-zinc-800 bg-zinc-950/90 backdrop-blur-sm px-6 py-3 flex items-center gap-4">
        {/* Title */}
        <h1 className="text-white font-bold text-lg shrink-0">Kalshi Sports</h1>

        {/* Balance */}
        <div className="flex-1 flex justify-center">
          <div className="flex flex-col items-center">
            <span className="text-xs text-zinc-500 uppercase tracking-wider">Balance</span>
            <span className="text-xl font-semibold text-white">{balanceDisplay()}</span>
          </div>
        </div>

        {/* Status + action */}
        <div className="flex items-center gap-3 shrink-0">
          {/* WS connection indicator */}
          <span
            title={connected ? "WebSocket connected" : "WebSocket disconnected"}
            className={`w-2 h-2 rounded-full transition-colors ${connected ? "bg-emerald-400" : "bg-zinc-600"}`}
          />

          {/* Running badge */}
          <div className="flex items-center gap-1.5">
            <span
              className={`w-2.5 h-2.5 rounded-full ${running ? "bg-emerald-400 animate-pulse" : "bg-red-500"}`}
            />
            <span className={`text-sm font-medium ${running ? "text-emerald-400" : "text-red-400"}`}>
              {running ? "Running" : "Stopped"}
            </span>
          </div>

          {running ? (
            <button
              onClick={handleStop}
              disabled={stopping}
              className="px-4 py-1.5 rounded-lg text-sm font-semibold bg-red-700 hover:bg-red-600 text-white transition-colors disabled:opacity-50"
            >
              {stopping ? "Stopping…" : "Stop Bot"}
            </button>
          ) : connected ? (
            <span className="text-xs text-zinc-600 italic">Configure below</span>
          ) : null}
        </div>
      </header>

      {/* Error banner */}
      {error && (
        <div className="mx-6 mt-4 p-3 bg-red-950 border border-red-800 rounded-lg text-red-300 text-sm flex items-center justify-between">
          <span>{error}</span>
          <button onClick={() => setError(null)} className="text-red-500 hover:text-red-300 ml-4 shrink-0">
            ✕
          </button>
        </div>
      )}

      {/* Main content */}
      <main className="flex-1 px-6 py-6 flex flex-col gap-6 max-w-7xl w-full mx-auto">

        {/* Waiting for WS to confirm state — avoid config flash on load */}
        {!connected && !snapshot && (
          <div className="flex items-center gap-2 text-zinc-500 text-sm py-4">
            <div className="w-4 h-4 border-2 border-zinc-600 border-t-emerald-400 rounded-full animate-spin" />
            Connecting…
          </div>
        )}

        {/* Sport tabs — shown when config or add-games panel is visible */}
        {((!running && connected) || (running && showConfig)) && (
          <div className="flex gap-1 bg-zinc-900 rounded-lg p-1 self-start">
            {(["nba", "tennis"] as const).map((s) => (
              <button
                key={s}
                onClick={() => setSport(s)}
                className={`px-4 py-1.5 rounded-md text-sm font-medium transition-colors ${
                  sport === s
                    ? "bg-zinc-700 text-white"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {s === "nba" ? "NBA" : "Tennis"}
              </button>
            ))}
          </div>
        )}

        {/* Config panel — when stopped */}
        {!running && connected && (
          <ConfigPanel
            markets={markets}
            marketsLoading={marketsLoading}
            onStart={handleStart}
            starting={starting}
          />
        )}

        {/* Add games panel — when running and user clicked "+ Add game" */}
        {running && showConfig && (
          <AddGamesPanel
            markets={markets}
            marketsLoading={marketsLoading}
            watchedTickers={new Set(positions.map((p) => p.ticker))}
            onAdd={handleAddTickers}
            onBack={() => setShowConfig(false)}
            adding={starting}
          />
        )}

        {/* Active positions */}
        {running && !showConfig && (
          <section className="flex flex-col gap-4">
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-semibold text-white">Active Positions</h2>
              <div className="flex items-center gap-4">
                <span className="text-sm text-zinc-500">{positions.length} game{positions.length !== 1 ? "s" : ""}</span>
                <button
                  onClick={() => { fetchMarkets(); setShowConfig(true) }}
                  className="text-sm text-emerald-400 hover:text-emerald-300 transition-colors"
                >
                  + Add game
                </button>
              </div>
            </div>

            {positions.length === 0 ? (
              <div className="bg-zinc-900 rounded-xl border border-zinc-800 p-8 text-center text-zinc-500 text-sm">
                No active positions. Bot is watching for opportunities…
              </div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
                {positions.map((pos) => (
                  <PositionCard key={pos.ticker} pos={pos} config={snapshot?.config ?? null} />
                ))}
              </div>
            )}

            {/* Config summary while running */}
            {snapshot?.config && (
              <div className="flex gap-6 text-sm text-zinc-500 mt-1">
                <span>Wager <span className="text-zinc-300">${snapshot.config.wager_per_game}</span></span>
                <span>ROI target <span className="text-zinc-300">{(snapshot.config.target_roi * 100).toFixed(0)}%</span></span>
                <span>Max entry <span className="text-zinc-300">{snapshot.config.leg1_max_price}¢</span></span>
              </div>
            )}
          </section>
        )}

        {/* Trade history */}
        <section className="flex flex-col gap-4">
          <div className="flex items-center justify-between">
            <h2 className="text-lg font-semibold text-white">Trade History</h2>
            <button
              onClick={fetchHistory}
              disabled={tradesLoading}
              className="text-xs text-zinc-400 hover:text-zinc-200 transition-colors disabled:opacity-50"
            >
              {tradesLoading ? "Refreshing…" : "Refresh"}
            </button>
          </div>

          <StatsBar trades={trades} />

          <div className="bg-zinc-900 rounded-xl border border-zinc-800 p-4">
            <TradeHistory trades={trades} />
          </div>
        </section>
      </main>
    </div>
  )
}
