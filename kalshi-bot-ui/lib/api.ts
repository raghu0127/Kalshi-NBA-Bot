const BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"
const TOKEN = process.env.NEXT_PUBLIC_API_SECRET ?? ""

function authHeaders(): HeadersInit {
  return {
    "Content-Type": "application/json",
    Authorization: `Bearer ${TOKEN}`,
  }
}

async function handleResponse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const body = await res.json()
      if (body?.detail) detail = body.detail
    } catch {
      // ignore parse errors
    }
    throw new Error(detail)
  }
  return res.json() as Promise<T>
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export type BotState =
  | "watching"
  | "leg1_placed"
  | "leg1_filled"
  | "leg2_placed"
  | "complete"
  | "cancelled"

export interface Position {
  ticker: string
  state: BotState
  leg1_price: number | null
  leg2_price: number | null
  contracts: number | null
  cost_dollars: number | null
  projected_profit: number | null
}

export interface Market {
  ticker: string
  title: string
  yes_ask: number | null
  no_ask: number | null
  volume: number | null
}

export interface Trade {
  id: number
  ticker: string
  leg1_price: number
  leg2_price: number
  contracts: number
  cost: number
  profit: number
  roi_pct: number
  completed_at: string
}

export interface Snapshot {
  running: boolean
  positions: Position[]
  config: {
    wager_per_game: number
    target_roi: number
    leg1_max_price: number
  } | null
}

export interface StatusResponse {
  running: boolean
  balance_cents: number | null
  balance_dollars: number | null
}

export interface MarketsResponse {
  markets: Market[]
}

export interface HistoryResponse {
  trades: Trade[]
}

// ---------------------------------------------------------------------------
// API functions
// ---------------------------------------------------------------------------

export async function getStatus(): Promise<StatusResponse> {
  const res = await fetch(`${BASE_URL}/api/status`, {
    headers: authHeaders(),
    cache: "no-store",
  })
  return handleResponse<StatusResponse>(res)
}

export async function getMarkets(sport: string = "nba"): Promise<MarketsResponse> {
  const res = await fetch(`${BASE_URL}/api/markets?sport=${sport}`, {
    headers: authHeaders(),
    cache: "no-store",
  })
  return handleResponse<MarketsResponse>(res)
}

export async function getHistory(limit = 50): Promise<HistoryResponse> {
  const res = await fetch(`${BASE_URL}/api/history?limit=${limit}`, {
    headers: authHeaders(),
    cache: "no-store",
  })
  return handleResponse<HistoryResponse>(res)
}

export async function startBot(
  wager: number,
  roi: number,
  tickers: string[],
  leg1MaxPrice = 40
): Promise<void> {
  const res = await fetch(`${BASE_URL}/api/bot/start`, {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify({
      wager,
      roi,
      tickers,
      leg1_max_price: leg1MaxPrice,
    }),
  })
  await handleResponse<unknown>(res)
}

export async function stopBot(): Promise<void> {
  const res = await fetch(`${BASE_URL}/api/bot/stop`, {
    method: "POST",
    headers: authHeaders(),
  })
  await handleResponse<unknown>(res)
}

export async function addTickers(tickers: string[]): Promise<void> {
  const res = await fetch(`${BASE_URL}/api/bot/add-tickers`, {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify({ tickers }),
  })
  await handleResponse<unknown>(res)
}
