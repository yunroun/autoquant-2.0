import { useEffect, useState, useRef } from 'react'
import { supabase } from './lib/supabase'
import { groupSoldPositions, positionStats, rowStats, BE_BAND_PCT } from './lib/positionStats'

// 시장별 신규 진입 토글 (sql/v8 bot_settings 컬럼). OFF 는 신규 매수만 막고 보유 감시·긴급 매도는 계속된다.
const MARKET_CONTROLS = [
  { market: 'CRYPTO', label: '코인', live: 'crypto_live_enabled', virtual: 'crypto_virtual_enabled' },
  { market: 'KR', label: '국내 주식', live: 'kr_live_enabled', virtual: 'kr_virtual_enabled' },
  { market: 'US', label: '미국 주식', live: 'us_live_enabled', virtual: 'us_virtual_enabled' },
]
const CONTROL_COLUMNS = MARKET_CONTROLS.flatMap(c => [c.live, c.virtual])
const LIVE_CAP_CEILING_KRW = 100000000   // config.LIVE_CRYPTO_CAP_CEILING_KRW / SQL CHECK 와 동일
import { Activity, TrendingUp, TrendingDown, Clock, Briefcase, PieChart as PieChartIcon, BarChart2, DollarSign, ChevronLeft, ChevronRight, Brain, AlertTriangle, Power, PauseCircle, PlayCircle, ShieldAlert } from 'lucide-react'
import { PieChart, Pie, Cell, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip as RechartsTooltip, ResponsiveContainer, Legend } from 'recharts'

function App() {
  const [trades, setTrades] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  
  const [currentPage, setCurrentPage] = useState(1)
  const itemsPerPage = 10
  
  const [exchangeRate, setExchangeRate] = useState(1350) 
  const [initialBudget] = useState(10000000)

  // New states for Ideas 1, 2, 3
  const [aiLogs, setAiLogs] = useState([])
  const [botSettings, setBotSettings] = useState({ global_pause: false, paused_tickers: [], live_capital: 0, upbit_capital: 0, kis_capital: 0 })
  const [fng, setFng] = useState(null) // Fear and Greed
  
  // States for AI Backtesting Tab
  const [activeTab, setActiveTab] = useState('live') // 'live' or 'backtest'
  const [backtestResults, setBacktestResults] = useState([])
  const [trainingLogs, setTrainingLogs] = useState([])

  const logsEndRef = useRef(null)

  // 관리자 로그인 (Supabase Auth). RLS 적용 후 일시정지/긴급매도는 로그인한 관리자만 가능
  const [session, setSession] = useState(null)
  const [loginOpen, setLoginOpen] = useState(false)
  const [loginEmail, setLoginEmail] = useState('')
  const [loginPassword, setLoginPassword] = useState('')

  // 실전 소액 캡 입력 초안 (편집 중에는 5초 폴링 값으로 덮어쓰지 않음)
  const [capDraft, setCapDraft] = useState({ order: '', exposure: '' })
  const [capDirty, setCapDirty] = useState(false)
  useEffect(() => {
    if (capDirty) return
    const fmt = (v) => (v === null || v === undefined ? '' : String(Math.round(Number(v))))
    setCapDraft({ order: fmt(botSettings.live_crypto_max_order_krw), exposure: fmt(botSettings.live_crypto_max_exposure_krw) })
  }, [botSettings.live_crypto_max_order_krw, botSettings.live_crypto_max_exposure_krw, capDirty])

  useEffect(() => {
    supabase.auth.getSession().then(({ data }) => setSession(data.session))
    const { data: listener } = supabase.auth.onAuthStateChange((_event, newSession) => setSession(newSession))
    return () => listener.subscription.unsubscribe()
  }, [])

  const handleLogin = async (e) => {
    e.preventDefault()
    const { error: loginError } = await supabase.auth.signInWithPassword({ email: loginEmail, password: loginPassword })
    if (loginError) {
      alert(`로그인 실패: ${loginError.message}`)
      return
    }
    setLoginPassword('')
    setLoginOpen(false)
  }

  const handleLogout = async () => {
    await supabase.auth.signOut()
  }

  const permissionHint = (err) => {
    const text = `${err?.code || ''} ${err?.message || ''}`
    if (/42501|permission|row-level|JWT|401|403/i.test(text)) return '\n(관리자 계정으로 로그인했는지 확인하세요)'
    return ''
  }

  useEffect(() => {
    fetchTrades()
    fetchExchangeRate()
    fetchBotData()
    fetchFearAndGreed()

    // 5초마다 봇 설정 및 거래 내역 자동 폴링 (웹소켓 끊김/미지원 대비 100% 실시간 보장)
    const interval = setInterval(() => {
      fetchBotData()
      fetchTrades()
    }, 5000)

    const channel = supabase
      .channel('schema-db-changes')
      .on('postgres_changes', { event: '*', schema: 'public', table: 'trades' }, () => fetchTrades())
      .on('postgres_changes', { event: '*', schema: 'public', table: 'bot_settings' }, () => fetchBotData())
      .on('postgres_changes', { event: '*', schema: 'public', table: 'ai_logs' }, () => fetchBotData())
      .on('postgres_changes', { event: '*', schema: 'public', table: 'backtest_results' }, () => fetchBacktestData())
      .on('postgres_changes', { event: '*', schema: 'public', table: 'training_logs' }, () => fetchBacktestData())
      .subscribe()

    return () => {
      clearInterval(interval)
      supabase.removeChannel(channel)
    }
  }, [])

  useEffect(() => {
    if (logsEndRef.current && logsEndRef.current.parentNode) {
      logsEndRef.current.parentNode.scrollTop = logsEndRef.current.parentNode.scrollHeight
    }
  }, [aiLogs])

  const fetchExchangeRate = async () => {
    try {
      const res = await fetch('https://open.er-api.com/v6/latest/USD')
      const data = await res.json()
      if (data && data.rates && data.rates.KRW) {
        setExchangeRate(data.rates.KRW)
      }
    } catch (err) {
      console.error("Exchange rate fetch error:", err)
    }
  }

  const fetchBotData = async () => {
    try {
      const { data: logsData } = await supabase.from('ai_logs').select('*').order('timestamp', { ascending: false }).limit(50)
      if (logsData) setAiLogs(logsData) // Removed .reverse() to show newest first

      const { data: settingsData } = await supabase.from('bot_settings').select('*').eq('id', 1).single()
      if (settingsData) {
        const controls = {}
        for (const col of CONTROL_COLUMNS) controls[col] = settingsData[col] === undefined ? true : settingsData[col] !== false
        setBotSettings({
          global_pause: settingsData.global_pause,
          paused_tickers: settingsData.paused_tickers || [],
          live_capital: settingsData.live_capital || 0,
          upbit_capital: settingsData.upbit_capital || 0,
          kis_capital: settingsData.kis_capital || 0,
          ...controls,
          live_crypto_max_order_krw: settingsData.live_crypto_max_order_krw ?? null,
          live_crypto_max_exposure_krw: settingsData.live_crypto_max_exposure_krw ?? null,
          // v8 SQL 적용 여부 (토글 컬럼이 응답에 있는지)
          v8_controls: Object.prototype.hasOwnProperty.call(settingsData, 'crypto_live_enabled'),
        })
      }
    } catch (err) {
      console.error('Failed to fetch bot data:', err)
    }
  }

  const fetchBacktestData = async () => {
    try {
      const { data: btData } = await supabase.from('backtest_results').select('*').order('created_at', { ascending: false })
      if (btData) setBacktestResults(btData)
      
      const { data: tlData } = await supabase.from('training_logs').select('*').order('created_at', { ascending: false }).limit(50)
      if (tlData) setTrainingLogs(tlData)
    } catch (err) {
      console.error('Failed to fetch backtest data:', err)
    }
  }

  // Fetch data when tab changes
  useEffect(() => {
    fetchBotData()
    fetchTrades()
    if (activeTab === 'backtest') {
      fetchBacktestData()
    }
  }, [activeTab])

  const fetchFearAndGreed = async () => {
    try {
      const res = await fetch('https://api.alternative.me/fng/')
      const data = await res.json()
      if (data && data.data && data.data[0]) {
        setFng(data.data[0])
        return
      }
    } catch (err) {
      console.warn('FNG direct fetch failed, trying proxy...', err)
    }
    // Fallback: try CORS proxy
    try {
      const res = await fetch('https://api.allorigins.win/get?url=' + encodeURIComponent('https://api.alternative.me/fng/'))
      const wrapper = await res.json()
      const data = JSON.parse(wrapper.contents)
      if (data && data.data && data.data[0]) {
        setFng(data.data[0])
        return
      }
    } catch (err2) {
      console.warn('FNG proxy fetch also failed:', err2)
    }
    // Final fallback: show a default value instead of infinite loading
    setFng({ value: '--', value_classification: '데이터 없음' })
  }

  const fetchTrades = async () => {
    try {
      const { data, error } = await supabase
        .from('trades')
        .select('*')
        // pending_sell(긴급 매도 대기)도 표시: 봇이 실제 체결을 확인하기 전까지는 아직 보유 중인 포지션이다
        .order('buy_time', { ascending: false })

      if (error) throw error
      setTrades(data || [])
    } catch (err) {
      console.error('Error fetching trades:', err.message)
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  // Live Price Fetcher (Frontend Only, doesn't hit DB)
  // Live Price Fetcher (WebSocket - No CORS, 100% Real-time)
  const activeCryptoTickers = trades
    .filter(t => t.status !== 'sold' && t.market === 'CRYPTO')
    .map(t => t.ticker)
    .sort()
    .join(',');

  useEffect(() => {
    let ws = null;
    if (!activeCryptoTickers) return;

    const codes = activeCryptoTickers.split(',').map(ticker => ticker.startsWith('KRW-') ? ticker : `KRW-${ticker}`);
    
    ws = new WebSocket('wss://api.upbit.com/websocket/v1');
    ws.onopen = () => {
      ws.send(JSON.stringify([
        { ticket: "autoquant-dashboard" },
        { type: "ticker", codes: codes }
      ]));
    };

    ws.onmessage = async (event) => {
      try {
        let text;
        if (event.data instanceof Blob) {
          text = await event.data.text();
        } else {
          text = event.data;
        }
        
        const data = JSON.parse(text);
        if (data && data.code && data.trade_price) {
          const symbol = data.code.replace('KRW-', '');
          setTrades(currentTrades => {
            let changed = false;
            const newTrades = currentTrades.map(t => {
              if (t.status !== 'sold' && t.market === 'CRYPTO' && t.ticker === symbol) {
                if (t.current_price !== data.trade_price) {
                  changed = true;
                  return { ...t, current_price: data.trade_price };
                }
              }
              return t;
            });
            return changed ? newTrades : currentTrades;
          });
        }
      } catch (err) {
        console.error("WS parse error:", err);
      }
    };

    ws.onerror = (err) => console.error("Upbit WS error:", err);

    return () => {
      if (ws) ws.close();
    };
  }, [activeCryptoTickers]);

  // --- Handlers ---
  const toggleGlobalPause = async () => {
    const prevPause = botSettings.global_pause
    const newPause = !prevPause
    setBotSettings(prev => ({ ...prev, global_pause: newPause }))
    const { error: updateError } = await supabase.from('bot_settings')
      .update({ global_pause: newPause, updated_at: new Date().toISOString() }).eq('id', 1)
    if (updateError) {
      console.error(updateError)
      setBotSettings(prev => ({ ...prev, global_pause: prevPause }))
      alert(`봇 일시정지 변경 실패: ${updateError.message}${permissionHint(updateError)}`)
    }
  }

  const toggleTickerPause = async (ticker) => {
    const prevTickers = [...(botSettings.paused_tickers || [])]
    let newTickers = [...prevTickers]
    if (newTickers.includes(ticker)) newTickers = newTickers.filter(t => t !== ticker)
    else {
      // 종목 일시정지는 해당 종목의 익절/손절 감시까지 멈춘다
      if (!window.confirm(`[${ticker}] 감시를 일시정지하면 익절/손절(트레일링 포함)도 실행되지 않습니다. 계속할까요?`)) return
      newTickers.push(ticker)
    }

    setBotSettings(prev => ({ ...prev, paused_tickers: newTickers }))
    const { error: updateError } = await supabase.from('bot_settings')
      .update({ paused_tickers: newTickers, updated_at: new Date().toISOString() }).eq('id', 1)
    if (updateError) {
      console.error(updateError)
      setBotSettings(prev => ({ ...prev, paused_tickers: prevTickers }))
      alert(`종목 일시정지 변경 실패: ${updateError.message}${permissionHint(updateError)}`)
    }
  }

  // bot_settings 부분 갱신 (낙관적 반영 → 실패 시 되돌림). 권한은 v7/v8 RLS + 컬럼 GRANT 가 최종 판단
  const updateBotSettings = async (patch, label) => {
    const prev = {}
    for (const k of Object.keys(patch)) prev[k] = botSettings[k]
    setBotSettings(p => ({ ...p, ...patch }))
    const { error: updateError } = await supabase.from('bot_settings')
      .update({ ...patch, updated_at: new Date().toISOString() }).eq('id', 1)
    if (updateError) {
      console.error(updateError)
      setBotSettings(p => ({ ...p, ...prev }))
      const hint = /PGRST204|column/i.test(`${updateError.code} ${updateError.message}`) ? '\n(sql/v8 마이그레이션 적용 여부를 확인하세요)' : ''
      alert(`${label} 변경 실패: ${updateError.message}${permissionHint(updateError)}${hint}`)
      return false
    }
    return true
  }

  const toggleMarketMode = async (control, mode) => {
    const col = control[mode]
    const next = !botSettings[col]
    const modeLabel = mode === 'live' ? '실전' : '가상'
    if (mode === 'live' && next && !window.confirm(`[${control.label}] 실전 신규 진입을 켭니다.\n실제 주문은 EC2 의 LIVE_* 설정이 True 일 때만 나갑니다. 계속할까요?`)) return
    if (!next && !window.confirm(`[${control.label}] ${modeLabel} 신규 진입을 끕니다.\n보유 포지션의 익절/손절 감시는 계속됩니다. 계속할까요?`)) return
    await updateBotSettings({ [col]: next }, `${control.label} ${modeLabel} 진입`)
  }

  const saveLiveCaps = async () => {
    const parse = (s, label) => {
      const t = String(s ?? '').replace(/[,\s원]/g, '')
      if (t === '') return { value: null }
      const v = Number(t)
      if (!Number.isFinite(v) || v < 0 || v > LIVE_CAP_CEILING_KRW) return { error: `${label}: 0 ~ ${LIVE_CAP_CEILING_KRW.toLocaleString()}원 사이 숫자로 입력하세요 (비우면 제한 없음)` }
      return { value: Math.round(v) }
    }
    const order = parse(capDraft.order, '1회 주문 상한')
    const exposure = parse(capDraft.exposure, '총 노출 상한')
    if (order.error || exposure.error) {
      alert(order.error || exposure.error)
      return
    }
    const ok = await updateBotSettings({ live_crypto_max_order_krw: order.value, live_crypto_max_exposure_krw: exposure.value }, '실전 소액 캡')
    if (ok) setCapDirty(false)
  }

  const emergencySell = async (trade) => {
    if (!trade || trade.status !== 'active') {
      alert('활성 상태의 거래만 긴급 매도할 수 있습니다.')
      return
    }
    if (!window.confirm(`정말 [${trade.ticker}] 종목을 즉시 시장가 매도하시겠습니까?\n(매도 요청 후 봇이 거래소 체결을 확인하면 '매도 완료'로 바뀝니다)`)) return

    // 1순위: request_panic_sell RPC (관리자 검증 + active → pending_sell 전환만 수행)
    let { error: rpcError } = await supabase.rpc('request_panic_sell', { p_trade_id: trade.id })

    // v7 마이그레이션 적용 전(함수 없음: PGRST202)에는 pending_sell 상태 전환으로 대체.
    // 어느 경우든 대시보드가 직접 'sold' 로 덮어쓰지 않는다 (실제 매도·sold 전환은 EC2 bot_monitor 담당).
    if (rpcError && rpcError.code === 'PGRST202') {
      const { error: updateError } = await supabase.from('trades')
        .update({ status: 'pending_sell' })
        .eq('id', trade.id).eq('status', 'active')
      rpcError = updateError
    }

    if (rpcError) {
      console.error(rpcError)
      alert(`긴급 매도 요청 실패: ${rpcError.message}${permissionHint(rpcError)}`)
      return
    }
    alert(`[${trade.ticker}] 긴급 매도 요청이 접수되었습니다.\n봇이 거래소 체결을 확인하면 매도 완료로 표시됩니다. (실패 시 텔레그램 경고)`)
    fetchTrades()
  }

  // --- Helpers ---
  const stringToColor = (str) => {
    let hash = 0;
    for (let i = 0; i < str.length; i++) {
        hash = str.charCodeAt(i) + ((hash << 5) - hash);
    }
    const hue = Math.abs(hash) % 360;
    return `hsl(${hue}, 80%, 65%)`; 
  }

  const formatCurrency = (val, market) => {
    if (val === null || val === undefined) return '-'
    if (market === 'US' || market === 'USD') {
      return new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(val)
    }
    return new Intl.NumberFormat('ko-KR', { style: 'currency', currency: 'KRW' }).format(val)
  }

  const formatDate = (dateString) => {
    if (!dateString) return '-'
    const d = new Date(dateString)
    if (isNaN(d.getTime())) return '-'
    return new Intl.DateTimeFormat('ko-KR', { 
      timeZone: 'Asia/Seoul',
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' 
    }).format(d)
  }

  // --- Loading / Error ---
  if (loading) {
    return (
      <div className="loading-spinner">
        <div className="spinner"></div>
        <p>AutoQuant 엔진에 연결 중입니다...</p>
      </div>
    )
  }

  if (error) {
    return (
      <div className="container" style={{ textAlign: 'center', marginTop: '5rem' }}>
        <div className="glass-card" style={{ border: '1px solid var(--danger)' }}>
          <h2 className="text-danger" style={{ marginBottom: '1rem' }}>연결 실패 (Connection Failed)</h2>
          <p>{error}</p>
        </div>
      </div>
    )
  }

  // --- Calculations ---
  const filteredTrades = trades.filter(t => {
    if (activeTab === 'live') return t.is_live === true;
    if (activeTab === 'virtual') return !t.is_live;
    return false;
  });

  const filteredAiLogs = aiLogs.filter(log => {
    if (activeTab === 'live') return log.is_live === true;
    if (activeTab === 'virtual') return !log.is_live;
    return false;
  });

  // pending_sell(긴급 매도 대기)은 봇이 체결을 확인하기 전까지 보유 중으로 취급
  const activeTrades = filteredTrades.filter(t => t.status === 'active' || t.status === 'pending_sell')
  
  const rawSoldTrades = filteredTrades.filter(t => t.status === 'sold');
  // 포지션 단위 묶음: position_id(sql/v8) 우선, 없으면 시장+티커+buy_time (분할 익절 행을 1건으로)
  const soldTrades = groupSoldPositions(rawSoldTrades, exchangeRate)
  const posStats = positionStats(soldTrades)
  const rowLevel = rowStats(rawSoldTrades)
  const winRate = posStats.winRate === null ? '-' : (posStats.winRate * 100).toFixed(1)
  const fmtPct = (v) => (v === null || v === undefined ? '-' : `${(v * 100).toFixed(1)}%`)

  let realizedPnL_KRW = 0
  soldTrades.forEach(t => { realizedPnL_KRW += t.pnl_krw })

  let totalInvestedKRW = 0
  let totalCurrentValueKRW = 0

  const assetPieData = activeTrades.map(t => {
    const isUSD = t.market === 'US'
    const currentPrice = t.current_price || t.buy_price
    
    const initialInvestedKRW = isUSD ? (t.buy_price * t.quantity * exchangeRate) : (t.buy_price * t.quantity)
    const currentValueKRW = isUSD ? (currentPrice * t.quantity * exchangeRate) : (currentPrice * t.quantity)
    
    totalInvestedKRW += initialInvestedKRW
    totalCurrentValueKRW += currentValueKRW

    return {
      name: t.ticker,
      fullName: t.name,
      value: currentValueKRW, 
      color: stringToColor(t.ticker),
      market: t.market
    }
  })

  const remainingCash = Math.max(0, initialBudget + realizedPnL_KRW - totalInvestedKRW)
  let actualTotalAssets = remainingCash + totalCurrentValueKRW
  let displayRemainingCash = remainingCash

  if (activeTab === 'live') {
    actualTotalAssets = (botSettings.live_capital !== undefined && botSettings.live_capital !== null) ? botSettings.live_capital : 0
    displayRemainingCash = Math.max(0, (botSettings.upbit_capital || actualTotalAssets) - totalCurrentValueKRW)
  }

  assetPieData.push({
    name: 'CASH',
    fullName: '보유 현금 (예수금)',
    value: displayRemainingCash,
    color: '#94a3b8', 
    market: 'KRW'
  })

  assetPieData.sort((a, b) => b.value - a.value)

  const CustomPieTooltip = ({ active, payload }) => {
    if (active && payload && payload.length) {
      const data = payload[0].payload
      const percent = ((data.value / actualTotalAssets) * 100).toFixed(1)
      return (
        <div className="glass-card" style={{ padding: '0.5rem 1rem', borderRadius: '8px' }}>
          <p style={{ color: data.color, fontWeight: 'bold', margin: '0 0 4px 0' }}>
            {data.fullName}
          </p>
          <p style={{ margin: 0, color: 'var(--text-primary)' }}>
            비중: {percent}%
          </p>
          <p style={{ margin: 0, color: 'var(--text-secondary)' }}>
            가치: {formatCurrency(data.value, 'KR')}
          </p>
        </div>
      );
    }
    return null;
  };

  const renderCustomizedLabel = ({ cx, cy, midAngle, innerRadius, outerRadius, percent, index, name }) => {
    if(percent < 0.05) return null; 
    const RADIAN = Math.PI / 180;
    const radius = innerRadius + (outerRadius - innerRadius) * 0.5;
    const x = cx + radius * Math.cos(-midAngle * RADIAN);
    const y = cy + radius * Math.sin(-midAngle * RADIAN);
  
    return (
      <text x={x} y={y} fill="white" textAnchor="middle" dominantBaseline="central" style={{ fontSize: '11px', fontWeight: 'bold', textShadow: '0px 1px 3px rgba(0,0,0,0.8)' }}>
        {name}
      </text>
    );
  };

  const barData = soldTrades.slice(0, 10).map((t, index) => {
    const pnlValue = ((t.sell_price - t.buy_price) / t.buy_price) * 100
    const pnlPercent = pnlValue.toFixed(2)
    return {
      uniqueId: `${t.ticker}-${t.id || index}`,
      name: t.ticker, 
      fullName: t.name,
      pnl: parseFloat(pnlPercent),
      fill: pnlValue > 0 ? '#10b981' : pnlValue < 0 ? '#ef4444' : '#94a3b8'
    }
  }).reverse()

  const CustomBarTooltip = ({ active, payload, label }) => {
    if (active && payload && payload.length) {
      const val = payload[0].value;
      const data = payload[0].payload;
      return (
        <div className="glass-card" style={{ padding: '0.5rem 1rem', borderRadius: '8px' }}>
          <p style={{ fontWeight: 'bold', margin: 0, color: 'var(--text-primary)' }}>{data.fullName}</p>
          <p style={{ color: val > 0 ? 'var(--success)' : 'var(--danger)', margin: 0 }}>
            수익률: {val > 0 ? '+' : ''}{val}%
          </p>
        </div>
      );
    }
    return null;
  };

  const totalPages = Math.ceil(soldTrades.length / itemsPerPage)
  const paginatedSoldTrades = soldTrades.slice(
    (currentPage - 1) * itemsPerPage,
    currentPage * itemsPerPage
  )

  const handlePrevPage = () => {
    if (currentPage > 1) setCurrentPage(p => p - 1)
  }
  const handleNextPage = () => {
    if (currentPage < totalPages) setCurrentPage(p => p + 1)
  }

  // Portfolio Risk logic
  const cryptoRatio = (totalCurrentValueKRW / actualTotalAssets) * 100 // Approximation, should be crypto specific but for demo we assume high investment is high risk
  const riskStatus = cryptoRatio > 60 ? { text: '경고 (위험 자산 편중)', color: 'var(--danger)' } 
                   : cryptoRatio > 30 ? { text: '보통', color: 'var(--warning)' }
                   : { text: '안정 (현금 확보됨)', color: 'var(--success)' };

  return (
    <div className="container">
      <header className="dashboard-header">
        <div className="title-section">
          <h1>AutoQuant 2.0</h1>
          <p>차세대 자율 주행 퀀트 터미널</p>
        </div>
        <div style={{ display: 'flex', gap: '1rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <button 
            onClick={toggleGlobalPause}
            style={{ 
              display: 'flex', alignItems: 'center', gap: '6px', 
              padding: '0.5rem 1rem', borderRadius: '2rem', 
              fontWeight: 'bold', cursor: 'pointer',
              background: botSettings.global_pause ? 'var(--danger-glow)' : 'var(--success-glow)',
              color: botSettings.global_pause ? 'var(--danger)' : 'var(--success)',
              border: `1px solid ${botSettings.global_pause ? 'var(--danger)' : 'var(--success)'}`
            }}
          >
            <Power size={18} />
            {botSettings.global_pause ? '봇 가동 중지됨 (Paused)' : '엔진 정상 가동중 (Active)'}
          </button>
          {session ? (
            <button
              onClick={handleLogout}
              title={session.user?.email}
              style={{ padding: '0.5rem 1rem', borderRadius: '2rem', cursor: 'pointer', background: 'transparent', color: 'var(--text-secondary)', border: '1px solid rgba(255,255,255,0.2)' }}
            >
              관리자 로그아웃
            </button>
          ) : loginOpen ? (
            <form onSubmit={handleLogin} style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
              <input type="email" required placeholder="관리자 이메일" value={loginEmail} onChange={e => setLoginEmail(e.target.value)}
                autoComplete="username" style={{ padding: '0.4rem 0.6rem', borderRadius: '8px' }} />
              <input type="password" required placeholder="비밀번호" value={loginPassword} onChange={e => setLoginPassword(e.target.value)}
                autoComplete="current-password" style={{ padding: '0.4rem 0.6rem', borderRadius: '8px' }} />
              <button type="submit" style={{ padding: '0.4rem 0.8rem', borderRadius: '8px', cursor: 'pointer' }}>로그인</button>
              <button type="button" onClick={() => setLoginOpen(false)} style={{ padding: '0.4rem 0.8rem', borderRadius: '8px', cursor: 'pointer' }}>취소</button>
            </form>
          ) : (
            <button
              onClick={() => setLoginOpen(true)}
              style={{ padding: '0.5rem 1rem', borderRadius: '2rem', cursor: 'pointer', background: 'transparent', color: 'var(--text-secondary)', border: '1px solid rgba(255,255,255,0.2)' }}
            >
              관리자 로그인
            </button>
          )}
          <div className="glass-card" style={{ padding: '0.5rem 1rem', display: 'flex', alignItems: 'center', gap: '8px', fontSize: '0.9rem' }}>
            <DollarSign size={16} className="text-success" />
            <span style={{ color: 'var(--text-secondary)' }}>실시간 환율:</span>
            <strong style={{ color: 'var(--text-primary)' }}>{formatCurrency(exchangeRate, 'KR')}/$</strong>
          </div>
        </div>
      </header>

      {/* Tabs Navigation */}
      <div style={{ display: 'flex', gap: '1rem', marginBottom: '2rem', borderBottom: '1px solid rgba(255,255,255,0.1)', paddingBottom: '0.5rem' }}>
        <button 
          onClick={() => setActiveTab('live')}
          style={{
            background: 'transparent', border: 'none',
            color: activeTab === 'live' ? 'var(--accent-primary)' : 'var(--text-muted)',
            fontWeight: activeTab === 'live' ? 'bold' : 'normal',
            fontSize: '1.1rem', cursor: 'pointer', padding: '0.5rem 1rem',
            borderBottom: activeTab === 'live' ? '2px solid var(--accent-primary)' : 'none'
          }}
        >
          💰 실시간 실전 투자
        </button>
        <button 
          onClick={() => setActiveTab('virtual')}
          style={{
            background: 'transparent', border: 'none',
            color: activeTab === 'virtual' ? 'var(--accent-primary)' : 'var(--text-muted)',
            fontWeight: activeTab === 'virtual' ? 'bold' : 'normal',
            fontSize: '1.1rem', cursor: 'pointer', padding: '0.5rem 1rem',
            borderBottom: activeTab === 'virtual' ? '2px solid var(--accent-primary)' : 'none'
          }}
        >
          🎮 실시간 가상 투자
        </button>
        <button 
          onClick={() => setActiveTab('backtest')}
          style={{
            background: 'transparent', border: 'none',
            color: activeTab === 'backtest' ? 'var(--accent-primary)' : 'var(--text-muted)',
            fontWeight: activeTab === 'backtest' ? 'bold' : 'normal',
            fontSize: '1.1rem', cursor: 'pointer', padding: '0.5rem 1rem',
            borderBottom: activeTab === 'backtest' ? '2px solid var(--accent-primary)' : 'none'
          }}
        >
          🧪 AI 백테스팅 학습실
        </button>
      </div>

      {/* 관리자 제어판: 시장 × 모드 신규 진입 토글 + 실전 코인 소액 캡 (로그인 시에만 표시, 권한은 RLS 가 최종 판단) */}
      {session && (activeTab === 'live' || activeTab === 'virtual') && (
        <div className="glass-card" style={{ marginBottom: '1.5rem', padding: '1rem 1.25rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px', marginBottom: '0.75rem' }}>
            <strong style={{ display: 'flex', alignItems: 'center', gap: '6px' }}><ShieldAlert size={16} /> 관리자 제어판 — 신규 진입 ON/OFF</strong>
            <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
              OFF 는 신규 매수·물타기만 막습니다. 보유 포지션 익절/손절 감시와 긴급 매도는 계속됩니다.
            </span>
          </div>
          {!botSettings.v8_controls && (
            <div style={{ fontSize: '0.85rem', color: 'var(--warning)', marginBottom: '0.75rem' }}>
              ⚠️ sql/v8 마이그레이션이 아직 적용되지 않아 제어 컬럼이 없습니다. (적용 전에는 봇이 모든 시장을 ON 으로 간주)
            </div>
          )}
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.9rem' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid rgba(255,255,255,0.1)', textAlign: 'left' }}>
                  <th style={{ padding: '0.4rem' }}>시장</th>
                  <th style={{ padding: '0.4rem' }}>실전 (is_live)</th>
                  <th style={{ padding: '0.4rem' }}>가상 (데이터 수집)</th>
                </tr>
              </thead>
              <tbody>
                {MARKET_CONTROLS.map(c => (
                  <tr key={c.market} style={{ borderBottom: '1px solid rgba(255,255,255,0.05)' }}>
                    <td style={{ padding: '0.4rem' }}>{c.label}{c.market !== 'CRYPTO' && <span style={{ color: 'var(--text-muted)', fontSize: '0.75rem' }}> (KIS 주문 미구현 → 실전 불가)</span>}</td>
                    {['live', 'virtual'].map(mode => {
                      const on = botSettings[c[mode]] !== false
                      return (
                        <td key={mode} style={{ padding: '0.4rem' }}>
                          <button
                            onClick={() => toggleMarketMode(c, mode)}
                            disabled={!botSettings.v8_controls}
                            style={{
                              padding: '0.25rem 0.8rem', borderRadius: '1rem', fontWeight: 'bold',
                              cursor: botSettings.v8_controls ? 'pointer' : 'not-allowed',
                              background: on ? 'var(--success-glow)' : 'var(--danger-glow)',
                              color: on ? 'var(--success)' : 'var(--danger)',
                              border: `1px solid ${on ? 'var(--success)' : 'var(--danger)'}`,
                            }}
                          >
                            {on ? 'ON' : 'OFF'}
                          </button>
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div style={{ display: 'flex', alignItems: 'flex-end', gap: '12px', flexWrap: 'wrap', marginTop: '1rem' }}>
            <label style={{ display: 'flex', flexDirection: 'column', fontSize: '0.8rem', color: 'var(--text-secondary)', gap: '4px' }}>
              실전 코인 1회 주문 상한 (원)
              <input type="text" inputMode="numeric" placeholder="비우면 제한 없음" value={capDraft.order}
                disabled={!botSettings.v8_controls}
                onChange={e => { setCapDirty(true); setCapDraft(d => ({ ...d, order: e.target.value })) }}
                style={{ padding: '0.4rem 0.6rem', borderRadius: '8px', width: '12rem' }} />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', fontSize: '0.8rem', color: 'var(--text-secondary)', gap: '4px' }}>
              실전 코인 총 노출 상한 (원)
              <input type="text" inputMode="numeric" placeholder="비우면 제한 없음" value={capDraft.exposure}
                disabled={!botSettings.v8_controls}
                onChange={e => { setCapDirty(true); setCapDraft(d => ({ ...d, exposure: e.target.value })) }}
                style={{ padding: '0.4rem 0.6rem', borderRadius: '8px', width: '12rem' }} />
            </label>
            <button onClick={saveLiveCaps} disabled={!botSettings.v8_controls || !capDirty}
              style={{ padding: '0.45rem 1rem', borderRadius: '8px', cursor: botSettings.v8_controls && capDirty ? 'pointer' : 'not-allowed' }}>
              캡 저장
            </button>
            {capDirty && (
              <button onClick={() => setCapDirty(false)} style={{ padding: '0.45rem 1rem', borderRadius: '8px', cursor: 'pointer' }}>되돌리기</button>
            )}
            <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
              현재: 1회 {botSettings.live_crypto_max_order_krw == null ? '제한 없음' : formatCurrency(botSettings.live_crypto_max_order_krw, 'KR')}
              {' / '}총 노출 {botSettings.live_crypto_max_exposure_krw == null ? '제한 없음' : formatCurrency(botSettings.live_crypto_max_exposure_krw, 'KR')}
              {' '}(상한 {formatCurrency(LIVE_CAP_CEILING_KRW, 'KR')}, 업비트 최소 주문 5,000원 미만이면 주문 안 함)
            </span>
          </div>
        </div>
      )}

      {activeTab === 'backtest' && (
        <div className="backtest-tab">
          <h2 style={{ marginBottom: '1rem', color: 'var(--accent-primary)' }}><Brain size={24} style={{ verticalAlign: 'middle', marginRight: '8px' }}/>AI 백테스팅 및 딥러닝 훈련 현황</h2>
          
          <div className="stats-grid" style={{ marginBottom: '2rem' }}>
            <div className="glass-card stat-card">
              <h3 style={{ color: 'var(--text-secondary)', marginBottom: '1rem' }}>최근 기술적 파라미터 최적화 (Phase 1)</h3>
              {backtestResults.length === 0 ? <p>결과 없음</p> : (
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', textAlign: 'left', borderCollapse: 'collapse' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid rgba(255,255,255,0.1)' }}>
                        <th style={{ padding: '0.5rem' }}>시장</th>
                        <th style={{ padding: '0.5rem' }}>전략</th>
                        <th style={{ padding: '0.5rem' }}>수익률</th>
                        <th style={{ padding: '0.5rem' }}>승률</th>
                        <th style={{ padding: '0.5rem' }}>매매횟수</th>
                      </tr>
                    </thead>
                    <tbody>
                      {backtestResults.slice(0, 5).map(res => (
                        <tr key={res.id} style={{ borderBottom: '1px solid rgba(255,255,255,0.05)' }}>
                          <td style={{ padding: '0.5rem' }}>{res.market_type}</td>
                          <td style={{ padding: '0.5rem' }}>{res.strategy_name}</td>
                          <td style={{ padding: '0.5rem', color: res.total_return >= 0 ? 'var(--success)' : 'var(--danger)' }}>{res.total_return.toFixed(2)}%</td>
                          <td style={{ padding: '0.5rem' }}>{res.win_rate.toFixed(1)}%</td>
                          <td style={{ padding: '0.5rem' }}>{res.total_trades}회</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="glass-card stat-card">
              <h3 style={{ color: 'var(--text-secondary)', marginBottom: '1rem' }}>최근 딥러닝 모델 학습 (Phase 2)</h3>
              {trainingLogs.length === 0 ? <p>결과 없음</p> : (
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', textAlign: 'left', borderCollapse: 'collapse' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid rgba(255,255,255,0.1)' }}>
                        <th style={{ padding: '0.5rem' }}>시장/모델</th>
                        <th style={{ padding: '0.5rem' }}>Epoch</th>
                        <th style={{ padding: '0.5rem' }}>Loss</th>
                        <th style={{ padding: '0.5rem' }}>Accuracy</th>
                      </tr>
                    </thead>
                    <tbody>
                      {trainingLogs.slice(0, 5).map(log => (
                        <tr key={log.id} style={{ borderBottom: '1px solid rgba(255,255,255,0.05)' }}>
                          <td style={{ padding: '0.5rem' }}>{log.market_type} ({log.model_version})</td>
                          <td style={{ padding: '0.5rem' }}>{log.epoch}</td>
                          <td style={{ padding: '0.5rem' }}>{log.val_loss?.toFixed(4)}</td>
                          <td style={{ padding: '0.5rem', color: log.val_accuracy > 50 ? 'var(--success)' : 'var(--warning)' }}>{log.val_accuracy?.toFixed(1)}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {(activeTab === 'live' || activeTab === 'virtual') && (
        <>
          {/* Control & Insights Grid */}
          <div className="stats-grid" style={{ marginBottom: '1.5rem' }}>
        
        {/* Market Sentiment Panel */}
        <div className="glass-card stat-card" style={{ flex: 1, minHeight: '150px' }}>
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px', color: 'var(--warning)' }}>
            <AlertTriangle size={16} /> 시장 심리 및 리스크 (Risk Index)
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '1rem' }}>
            <div>
              <div style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>Fear & Greed Index</div>
              {fng ? (
                <div style={{ fontSize: '1.8rem', fontWeight: 'bold', color: parseInt(fng.value) > 50 ? 'var(--success)' : 'var(--danger)' }}>
                  {fng.value} <span style={{ fontSize: '1rem' }}>({fng.value_classification})</span>
                </div>
              ) : <div style={{ fontSize: '1.5rem' }}>Loading...</div>}
            </div>
            <div style={{ textAlign: 'right' }}>
              <div style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>포트폴리오 리스크</div>
              <div style={{ fontSize: '1.2rem', fontWeight: 'bold', color: riskStatus.color }}>
                {riskStatus.text}
              </div>
            </div>
          </div>
          
          {fng && (
            <div style={{ marginTop: '2rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', color: 'var(--text-secondary)', marginBottom: '0.5rem' }}>
                <span>Extreme Fear</span>
                <span>Extreme Greed</span>
              </div>
              <div style={{ width: '100%', height: '8px', backgroundColor: 'rgba(255,255,255,0.1)', borderRadius: '4px', overflow: 'hidden', position: 'relative' }}>
                <div style={{ 
                  position: 'absolute', top: 0, left: 0, height: '100%', 
                  width: `${fng.value}%`, 
                  background: `linear-gradient(90deg, var(--danger) 0%, var(--warning) 50%, var(--success) 100%)`,
                  borderRadius: '4px'
                }}></div>
                <div style={{ 
                  position: 'absolute', top: '-2px', left: `calc(${fng.value}% - 2px)`, 
                  width: '4px', height: '12px', backgroundColor: 'white', borderRadius: '2px',
                  boxShadow: '0 0 4px rgba(0,0,0,0.5)'
                }}></div>
              </div>
              
              <div style={{ marginTop: '1.5rem', padding: '1rem', background: 'rgba(255,255,255,0.03)', borderRadius: '8px', border: '1px solid rgba(255,255,255,0.05)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.5rem' }}>
                  <span style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>자동 매매 상태</span>
                  <span style={{ fontSize: '0.85rem', fontWeight: 'bold', color: !botSettings.global_pause ? 'var(--success)' : 'var(--danger)' }}>
                    {!botSettings.global_pause ? '활성화 (Active)' : '일시정지 (Paused)'}
                  </span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>안전 마진 (Safety Margin)</span>
                  <span style={{ fontSize: '0.85rem', fontWeight: 'bold', color: 'var(--accent-primary)' }}>
                    적용됨 (Active)
                  </span>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* AI Logs Feed Panel */}
        <div className="glass-card stat-card ai-insights-panel" style={{ flex: 2, minHeight: '150px', maxHeight: '400px', overflowY: 'auto' }}>
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px', color: 'var(--accent-primary)', position: 'sticky', top: 0, backgroundColor: 'var(--bg-primary)', paddingBottom: '0.5rem', zIndex: 1 }}>
            <Brain size={16} /> AI 라이브 인사이트 (Live Insights)
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.8rem', marginTop: '0.5rem' }}>
            {filteredAiLogs.length === 0 ? (
              <div style={{ color: 'var(--text-muted)', fontSize: '0.9rem' }}>AI의 최근 판단 기록이 없습니다.</div>
            ) : (
              filteredAiLogs.map((log, i) => (
                <div key={i} style={{ padding: '0.8rem', background: 'rgba(99, 102, 241, 0.05)', borderRadius: '8px', borderLeft: '3px solid var(--accent-primary)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                    <strong style={{ fontSize: '0.9rem' }}>{log.ticker} <span style={{ color: 'var(--text-muted)', fontWeight: 'normal', fontSize: '0.8rem' }}>({log.decision || (log.score >= 7 ? 'BUY' : log.score >= 4 ? 'HOLD' : 'SKIP')})</span></strong>
                    <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>{formatDate(log.timestamp)}</span>
                  </div>
                  <div style={{ fontSize: '0.85rem', color: 'var(--text-secondary)', lineHeight: 1.4 }}>
                    {log.reasoning || log.message || 'AI 분석 완료'}
                  </div>
                </div>
              ))
            )}
            <div ref={logsEndRef} />
          </div>
        </div>
      </div>

      {/* Metrics Grid */}
      <div className="stats-grid">
        <div className="glass-card stat-card">
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Briefcase size={16} /> 총 자산 (Total Asset)
          </div>
          <div className="stat-value text-accent">
            {formatCurrency(actualTotalAssets, 'KR')}
            <span style={{ fontSize: '1rem', color: (totalCurrentValueKRW - totalInvestedKRW + realizedPnL_KRW) >= 0 ? 'var(--success)' : 'var(--danger)', marginLeft: '10px' }}>
              ({(totalCurrentValueKRW - totalInvestedKRW + realizedPnL_KRW) >= 0 ? '+' : ''}
              {(activeTab === 'live' 
                ? (actualTotalAssets > 0 ? (((totalCurrentValueKRW - totalInvestedKRW + realizedPnL_KRW) / actualTotalAssets) * 100).toFixed(2) : '0.00')
                : (((totalCurrentValueKRW - totalInvestedKRW + realizedPnL_KRW) / initialBudget) * 100).toFixed(2)
              )}%)
            </span>
          </div>
          {activeTab === 'live' ? (
            <div style={{ marginTop: '10px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', color: 'var(--text-muted)', background: 'rgba(255,255,255,0.04)', borderRadius: '6px', padding: '5px 8px' }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
                  <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: '#f7a600', display: 'inline-block' }}></span>
                  업비트 (Upbit)
                </span>
                <span style={{ color: 'var(--text-secondary)', fontWeight: '600' }}>
                  {formatCurrency(botSettings.upbit_capital > 0 ? botSettings.upbit_capital : actualTotalAssets, 'KR')}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', color: 'var(--text-muted)', background: 'rgba(255,255,255,0.04)', borderRadius: '6px', padding: '5px 8px' }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
                  <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: '#2563eb', display: 'inline-block' }}></span>
                  한국투자증권 (KIS)
                </span>
                <span style={{ color: 'var(--text-secondary)', fontWeight: '600' }}>
                  {formatCurrency(botSettings.kis_capital, 'KR')}
                </span>
              </div>
            </div>
          ) : (
            <div className="stat-subtitle" style={{ display: 'flex', justifyContent: 'space-between', marginTop: '8px' }}>
              <span>보유 가치: {formatCurrency(totalCurrentValueKRW, 'KR')}</span>
              <span>현금: {formatCurrency(displayRemainingCash, 'KR')}</span>
            </div>
          )}
        </div>

        <div className="glass-card stat-card">
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <TrendingUp size={16} /> 누적 승률 (포지션 단위) / 실현 손익
          </div>
          <div className="stat-value text-success">
            {winRate}{winRate === '-' ? '' : '%'}
          </div>
          <div className="stat-subtitle" style={{ display: 'flex', justifyContent: 'space-between', marginTop: '8px' }}>
            <span title={`|수익률| ≤ ${BE_BAND_PCT}% 는 본전, 승률은 본전 제외`}>
              포지션 {posStats.count}건: {posStats.wins} 승 / {posStats.losses} 패 / {posStats.breakeven} 본전
            </span>
            <span style={{ color: realizedPnL_KRW >= 0 ? 'var(--success)' : 'var(--danger)' }}>
              {realizedPnL_KRW >= 0 ? '+' : ''}{formatCurrency(realizedPnL_KRW, 'KR')}
            </span>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '4px 12px', marginTop: '8px', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
            <span>PF: <strong>{posStats.profitFactor === null ? (posStats.grossProfit > 0 ? '∞' : '-') : posStats.profitFactor.toFixed(2)}</strong></span>
            <span title="수익률 ÷ 최초 손절 폭 (initial_stop 이 기록된 포지션만)">
              R 기대값: <strong>{posStats.expectancyR === null ? '-' : `${posStats.expectancyR >= 0 ? '+' : ''}${posStats.expectancyR.toFixed(2)}R`}</strong>
              {posStats.rCount > 0 && posStats.rCount < posStats.count ? ` (n=${posStats.rCount})` : ''}
            </span>
            <span>본전 비율: <strong>{fmtPct(posStats.breakevenRatio)}</strong></span>
            <span title="분할 익절 1건을 각각 1건으로 센 기존 방식 (승률이 부풀려짐)">
              행 단위 승률: <strong>{fmtPct(rowLevel.winRate)}</strong> ({rowLevel.count}행)
            </span>
          </div>
        </div>

        <div className="glass-card stat-card">
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Activity size={16} /> 총 매매 횟수
          </div>
          <div className="stat-value">{soldTrades.length + activeTrades.length}</div>
          <div className="stat-subtitle" style={{ marginTop: '8px' }}>
            AI 엔진 전체 실행 건수
          </div>
        </div>
      </div>

      {/* Charts Grid */}
      <div className="stats-grid">
        {/* Pie Chart */}
        <div className="glass-card stat-card" style={{ padding: '1.5rem', minHeight: '300px' }}>
          <h3 style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '1rem', color: 'var(--text-secondary)', fontSize: '1.1rem' }}>
            <PieChartIcon size={20} /> 실시간 자산 비중 (Live Distribution)
          </h3>
          <div style={{ height: '300px', width: '100%' }}>
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={assetPieData}
                  cx="50%"
                  cy="50%"
                  innerRadius={60}
                  outerRadius={100}
                  paddingAngle={2}
                  dataKey="value"
                  stroke="none"
                  labelLine={false}
                  label={renderCustomizedLabel}
                >
                  {assetPieData.map((entry, index) => (
                    <Cell key={`cell-${index}`} fill={entry.color} />
                  ))}
                </Pie>
                <RechartsTooltip content={<CustomPieTooltip />} />
                <Legend 
                  layout="horizontal" 
                  verticalAlign="bottom" 
                  align="center"
                  wrapperStyle={{ fontSize: '12px', paddingTop: '10px' }}
                />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* Bar Chart */}
        <div className="glass-card stat-card" style={{ padding: '1.5rem', minHeight: '300px' }}>
          <h3 style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '1rem', color: 'var(--text-secondary)', fontSize: '1.1rem' }}>
            <BarChart2 size={20} /> 최근 10개 매매 수익률 (%)
          </h3>
          {barData.length === 0 ? (
            <div className="empty-state" style={{ height: '200px', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
              완료된 매매 내역이 없습니다.
            </div>
          ) : (
            <div style={{ height: '300px', width: '100%' }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={barData} margin={{ top: 20, right: 10, left: -20, bottom: 20 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.05)" vertical={false} />
                  <XAxis dataKey="uniqueId" tickFormatter={(val) => val.split('-')[0]} tick={{ fill: 'var(--text-muted)', fontSize: 11 }} axisLine={false} tickLine={false} />
                  <YAxis tick={{ fill: 'var(--text-muted)', fontSize: 11 }} axisLine={false} tickLine={false} />
                  <RechartsTooltip content={<CustomBarTooltip />} cursor={{ fill: 'rgba(255,255,255,0.05)' }} />
                  <Bar dataKey="pnl" radius={[4, 4, 4, 4]}>
                    {barData.map((entry, index) => (
                      <Cell key={`cell-${index}`} fill={entry.fill} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      </div>

      {/* Active Trades Table */}
      <section className="table-section glass-card">
        <div className="section-header">
          <h2 className="section-title">
            <Activity size={24} className="text-accent" /> 현재 보유 종목 (Live)
          </h2>
        </div>
        <div className="table-container">
          {activeTrades.length === 0 ? (
            <div className="empty-state">현재 보유 중인 종목이 없습니다.</div>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>자산 (Asset)</th>
                  <th>매수 단가 (Buy)</th>
                  <th>현재가 (Current)</th>
                  <th>수익률 (PnL)</th>
                  <th>목표가 (Target)</th>
                  <th>손절가 (Stop)</th>
                  <th>매수 금액 (Invested)</th>
                  <th>가치 (Value)</th>
                  <th>원격 제어 (Control)</th>
                </tr>
              </thead>
              <tbody>
                {activeTrades.map(trade => {
                  const assetColor = stringToColor(trade.ticker);
                  const isUSD = trade.market === 'US'
                  
                  // Use current_price updated by bot monitor, fallback to buy_price
                  const currentPrice = trade.current_price || trade.buy_price
                  const investedUSD = trade.buy_price * trade.quantity;
                  const investedKRW = isUSD ? investedUSD * exchangeRate : investedUSD;
                  const currentValueUSD = currentPrice * trade.quantity;
                  const currentValueKRW = isUSD ? currentValueUSD * exchangeRate : currentValueUSD;
                  
                  const pnl = ((currentPrice - trade.buy_price) / trade.buy_price) * 100
                  const isWin = pnl > 0

                  const isPaused = botSettings.paused_tickers && botSettings.paused_tickers.includes(trade.ticker)

                  return (
                    <tr key={trade.id} style={{ opacity: isPaused ? 0.6 : 1, transition: 'opacity 0.3s' }}>
                      <td>
                        <div className="market-icon" style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                          <div style={{ width: '12px', height: '12px', borderRadius: '50%', backgroundColor: assetColor, boxShadow: `0 0 8px ${assetColor}80` }}></div>
                          <span className={`badge ${trade.market === 'CRYPTO' ? 'badge-crypto' : 'badge-stock'}`}>
                            {trade.market}
                          </span>
                          <div>
                            <div className="market-symbol">{trade.ticker}</div>
                            <div className="market-name">{trade.name}</div>
                          </div>
                        </div>
                      </td>
                      <td style={{ color: 'var(--text-secondary)' }}>{formatCurrency(trade.buy_price, trade.market)}</td>
                      <td style={{ fontWeight: 600 }}>{formatCurrency(currentPrice, trade.market)}</td>
                      <td>
                        <span style={{ color: isWin ? 'var(--success)' : pnl < 0 ? 'var(--danger)' : 'var(--text-primary)', fontWeight: 'bold' }}>
                          {pnl > 0 ? '+' : ''}{pnl.toFixed(2)}%
                        </span>
                      </td>
                      <td className="text-success" style={{ fontSize: '0.9rem' }}>{formatCurrency(trade.target_price, trade.market)}</td>
                      <td className="text-danger" style={{ fontSize: '0.9rem' }}>{formatCurrency(trade.stop_loss, trade.market)}</td>
                      <td style={{ color: 'var(--text-secondary)' }}>
                        {isUSD ? (
                          <div style={{ display: 'flex', flexDirection: 'column' }}>
                            <span>{formatCurrency(investedUSD, 'US')}</span>
                            <span style={{ fontSize: '0.8em', opacity: 0.7 }}>({formatCurrency(investedKRW, 'KR')})</span>
                          </div>
                        ) : (
                          formatCurrency(investedUSD, trade.market)
                        )}
                      </td>
                      <td style={{ fontWeight: 600 }}>
                        {isUSD ? (
                          <div style={{ display: 'flex', flexDirection: 'column' }}>
                            <span>{formatCurrency(currentValueUSD, 'US')}</span>
                            <span style={{ fontSize: '0.8em', opacity: 0.7, fontWeight: 'normal' }}>({formatCurrency(currentValueKRW, 'KR')})</span>
                          </div>
                        ) : (
                          formatCurrency(currentValueKRW, 'KR')
                        )}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: '8px' }}>
                          <button 
                            onClick={() => toggleTickerPause(trade.ticker)}
                            title={isPaused ? "감시 재개" : "익절/손절 감시 일시정지"}
                            style={{ background: 'transparent', border: '1px solid var(--warning)', color: 'var(--warning)', borderRadius: '6px', padding: '4px', cursor: 'pointer', display: 'flex', alignItems: 'center' }}
                          >
                            {isPaused ? <PlayCircle size={18} /> : <PauseCircle size={18} />}
                          </button>
                          <button
                            onClick={() => emergencySell(trade)}
                            disabled={trade.status === 'pending_sell'}
                            title={trade.status === 'pending_sell' ? '긴급 매도 요청 처리 중 (봇이 거래소 체결 확인 대기)' : '즉시 시장가 매도'}
                            style={{ background: 'var(--danger-glow)', border: '1px solid var(--danger)', color: 'var(--danger)', borderRadius: '6px', padding: '4px 8px', cursor: trade.status === 'pending_sell' ? 'wait' : 'pointer', opacity: trade.status === 'pending_sell' ? 0.6 : 1, display: 'flex', alignItems: 'center', gap: '4px', fontSize: '0.8rem', fontWeight: 'bold' }}
                          >
                            <ShieldAlert size={16} /> {trade.status === 'pending_sell' ? '매도 대기중' : '매도'}
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>

      {/* Trade History Table */}
      <section className="table-section glass-card" style={{ marginTop: '2rem', marginBottom: '4rem' }}>
        <div className="section-header">
          <h2 className="section-title">
            <Clock size={24} style={{ color: 'var(--text-secondary)' }} /> 매매 내역 (History)
          </h2>
        </div>
        <div className="table-container">
          {soldTrades.length === 0 ? (
            <div className="empty-state">완료된 매매 내역이 없습니다.</div>
          ) : (
            <>
              <table>
                <thead>
                  <tr>
                    <th>자산 (Asset)</th>
                    <th>매수 / 매도 단가</th>
                    <th>수익률 (PnL)</th>
                    <th>매도 사유 (Reason)</th>
                    <th>매도 시간 (Time)</th>
                  </tr>
                </thead>
                <tbody>
                  {paginatedSoldTrades.map(trade => {
                    const pnl = ((trade.sell_price - trade.buy_price) / trade.buy_price) * 100
                    const isWin = pnl > 0
                    const assetColor = stringToColor(trade.ticker);
                    
                    return (
                      <tr key={trade.id}>
                        <td>
                          <div className="market-icon" style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                            <div style={{ width: '10px', height: '10px', borderRadius: '50%', backgroundColor: assetColor }}></div>
                            <span className="badge badge-sold">{trade.market}</span>
                            <div>
                              <div className="market-symbol">{trade.ticker}</div>
                              <div className="market-name">{trade.name}</div>
                            </div>
                          </div>
                        </td>
                        <td>
                          <div style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>매수: {formatCurrency(trade.buy_price, trade.market)}</div>
                          <div style={{ fontWeight: 600 }}>{trade.parts && trade.parts.length > 1 ? '평균 매도:' : '매도:'} {formatCurrency(trade.sell_price, trade.market)}</div>
                        </td>
                        <td>
                          <span className={`badge ${isWin ? 'badge-active' : ''}`} style={{ 
                            backgroundColor: isWin ? 'var(--success-glow)' : 'var(--danger-glow)',
                            color: isWin ? 'var(--success)' : 'var(--danger)',
                            border: 'none'
                          }}>
                            {isWin ? <TrendingUp size={14} style={{ marginRight: '4px' }}/> : <TrendingDown size={14} style={{ marginRight: '4px' }}/>}
                            {pnl > 0 ? '+' : ''}{pnl.toFixed(2)}%
                          </span>
                        </td>
                        <td className="stat-subtitle" style={{ maxWidth: '280px', whiteSpace: 'normal', lineHeight: 1.4 }}>
                          <div style={{ fontWeight: 600, color: 'var(--text-primary)', marginBottom: trade.parts && trade.parts.length > 1 ? '6px' : '0' }}>
                            {trade.parts && trade.parts.length > 1 ? '분할 매도 (합산됨)' : (trade.sell_reason || 'Manual/System')}
                          </div>
                          {trade.parts && trade.parts.length > 1 && (
                            <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)', display: 'flex', flexDirection: 'column', gap: '3px' }}>
                              {trade.parts.map((p, idx) => {
                                const partPnl = ((p.sell_price - p.buy_price) / p.buy_price) * 100;
                                const isPartWin = partPnl > 0;
                                const shortReason = p.sell_reason ? p.sell_reason.split('(')[0].trim() : '';
                                return (
                                  <div key={p.id || idx}>
                                    ↳ {idx + 1}차: {formatCurrency(p.sell_price, p.market)}
                                    <span style={{ color: isPartWin ? 'var(--success)' : 'var(--danger)', marginLeft: '4px', fontWeight: 600 }}>
                                      ({partPnl > 0 ? '+' : ''}{partPnl.toFixed(1)}%)
                                    </span>
                                    {shortReason && <span style={{ opacity: 0.8, marginLeft: '6px' }}>- {shortReason}</span>}
                                  </div>
                                );
                              })}
                            </div>
                          )}
                        </td>
                        <td className="stat-subtitle">
                          <div>{formatDate(trade.sell_time)}</div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              
              {/* Pagination Controls */}
              {totalPages > 1 && (
                <div className="pagination" style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: '1rem', padding: '1rem 0', marginTop: '1rem', borderTop: '1px solid rgba(255,255,255,0.05)' }}>
                  <button 
                    onClick={handlePrevPage} 
                    disabled={currentPage === 1}
                    className="btn-icon"
                    style={{ background: 'transparent', border: '1px solid rgba(255,255,255,0.1)', color: currentPage === 1 ? 'var(--text-muted)' : 'var(--text-primary)', padding: '0.5rem', borderRadius: '8px', cursor: currentPage === 1 ? 'not-allowed' : 'pointer' }}
                  >
                    <ChevronLeft size={20} />
                  </button>
                  <span style={{ fontSize: '0.9rem', color: 'var(--text-secondary)' }}>
                    {currentPage} / {totalPages}
                  </span>
                  <button 
                    onClick={handleNextPage} 
                    disabled={currentPage === totalPages}
                    className="btn-icon"
                    style={{ background: 'transparent', border: '1px solid rgba(255,255,255,0.1)', color: currentPage === totalPages ? 'var(--text-muted)' : 'var(--text-primary)', padding: '0.5rem', borderRadius: '8px', cursor: currentPage === totalPages ? 'not-allowed' : 'pointer' }}
                  >
                    <ChevronRight size={20} />
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      </section>
        </>
      )}

    </div>
  )
}

export default App
