import { useEffect, useState } from 'react'
import { supabase } from './lib/supabase'
import { Activity, TrendingUp, TrendingDown, Clock, Briefcase, PieChart as PieChartIcon, BarChart2 } from 'lucide-react'
import { PieChart, Pie, Cell, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts'

function App() {
  const [trades, setTrades] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  useEffect(() => {
    fetchTrades()

    // Optionally set up real-time subscription here
    const channel = supabase
      .channel('schema-db-changes')
      .on('postgres_changes', { event: '*', schema: 'public', table: 'trades' }, payload => {
        console.log('Change received!', payload)
        fetchTrades()
      })
      .subscribe()

    return () => {
      supabase.removeChannel(channel)
    }
  }, [])

  const fetchTrades = async () => {
    try {
      const { data, error } = await supabase
        .from('trades')
        .select('*')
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
          <p className="stat-subtitle" style={{ marginTop: '1rem' }}>
            Supabase 설정이 올바른지 확인해 주세요.
          </p>
        </div>
      </div>
    )
  }

  // Calculate Metrics
  const activeTrades = trades.filter(t => t.status === 'active')
  const soldTrades = trades.filter(t => t.status === 'sold')
  
  const winTrades = soldTrades.filter(t => t.sell_price > t.buy_price)
  const lossTrades = soldTrades.filter(t => t.sell_price <= t.buy_price)
  const winRate = soldTrades.length > 0 
    ? ((winTrades.length / soldTrades.length) * 100).toFixed(1) 
    : 0

  const formatCurrency = (val, market) => {
    if (val === null || val === undefined) return '-'
    if (market === 'US') {
      return new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(val)
    }
    return new Intl.NumberFormat('ko-KR', { style: 'currency', currency: 'KRW' }).format(val)
  }

  const formatDate = (dateString) => {
    if (!dateString) return '-'
    const d = new Date(dateString)
    return new Intl.DateTimeFormat('ko-KR', { 
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' 
    }).format(d)
  }

  // Chart Data Preparation
  const cryptoCount = activeTrades.filter(t => t.market === 'CRYPTO').length
  const usCount = activeTrades.filter(t => t.market === 'US').length
  const krCount = activeTrades.filter(t => t.market === 'KR').length
  
  const pieData = [
    { name: '암호화폐', value: cryptoCount, color: '#f59e0b' },
    { name: '미국 주식', value: usCount, color: '#6366f1' },
    { name: '한국 주식', value: krCount, color: '#10b981' },
  ].filter(d => d.value > 0) // Only show non-zero
  
  // Custom Tooltip for PieChart
  const CustomPieTooltip = ({ active, payload }) => {
    if (active && payload && payload.length) {
      return (
        <div className="glass-card" style={{ padding: '0.5rem 1rem', borderRadius: '8px' }}>
          <p style={{ color: payload[0].payload.color, fontWeight: 'bold', margin: 0 }}>
            {payload[0].name}: {payload[0].value} 종목
          </p>
        </div>
      );
    }
    return null;
  };

  const barData = soldTrades.slice(0, 10).map(t => {
    const isCrypto = t.market === 'CRYPTO'
    // Simplified PnL logic for visualization (percentage)
    const pnlPercent = (((t.sell_price - t.buy_price) / t.buy_price) * 100).toFixed(2)
    return {
      name: t.name,
      pnl: parseFloat(pnlPercent),
      fill: pnlPercent > 0 ? '#10b981' : '#ef4444' // Green for win, Red for loss
    }
  }).reverse() // Chronological order (left to right)

  const CustomBarTooltip = ({ active, payload, label }) => {
    if (active && payload && payload.length) {
      const val = payload[0].value;
      return (
        <div className="glass-card" style={{ padding: '0.5rem 1rem', borderRadius: '8px' }}>
          <p style={{ fontWeight: 'bold', margin: 0, color: 'var(--text-primary)' }}>{label}</p>
          <p style={{ color: val > 0 ? 'var(--success)' : 'var(--danger)', margin: 0 }}>
            수익률: {val > 0 ? '+' : ''}{val}%
          </p>
        </div>
      );
    }
    return null;
  };

  return (
    <div className="container">
      <header className="dashboard-header">
        <div className="title-section">
          <h1>AutoQuant 2.0</h1>
          <p>차세대 자율 주행 퀀트 터미널</p>
        </div>
        <div className="status-indicator">
          <span className="badge badge-active" style={{ fontSize: '0.85rem' }}>
            <span style={{ display: 'inline-block', width: '8px', height: '8px', borderRadius: '50%', backgroundColor: 'var(--success)', marginRight: '6px' }}></span>
            엔진 온라인
          </span>
        </div>
      </header>

      {/* Metrics Grid */}
      <div className="stats-grid">
        <div className="glass-card stat-card">
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Briefcase size={16} /> 현재 보유 종목
          </div>
          <div className="stat-value text-accent">{activeTrades.length}</div>
          <div className="stat-subtitle">포트폴리오 운용 중</div>
        </div>

        <div className="glass-card stat-card">
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <TrendingUp size={16} /> 누적 승률
          </div>
          <div className="stat-value text-success">{winRate}%</div>
          <div className="stat-subtitle">{winTrades.length} 승 / {lossTrades.length} 패</div>
        </div>

        <div className="glass-card stat-card">
          <div className="stat-title" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Activity size={16} /> 총 매매 횟수
          </div>
          <div className="stat-value">{trades.length}</div>
          <div className="stat-subtitle">AI 엔진 전체 실행 건수</div>
        </div>
      </div>

      {/* Charts Grid */}
      <div className="stats-grid">
        {/* Pie Chart */}
        <div className="glass-card stat-card" style={{ padding: '1.5rem', minHeight: '300px' }}>
          <h3 style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '1rem', color: 'var(--text-secondary)', fontSize: '1.1rem' }}>
            <PieChartIcon size={20} /> 자산 비중 (Asset Distribution)
          </h3>
          {pieData.length === 0 ? (
            <div className="empty-state" style={{ height: '200px', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
              보유 중인 자산이 없습니다.
            </div>
          ) : (
            <div style={{ height: '250px', width: '100%' }}>
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={pieData}
                    cx="50%"
                    cy="50%"
                    innerRadius={60}
                    outerRadius={80}
                    paddingAngle={5}
                    dataKey="value"
                    stroke="none"
                  >
                    {pieData.map((entry, index) => (
                      <Cell key={`cell-${index}`} fill={entry.color} />
                    ))}
                  </Pie>
                  <Tooltip content={<CustomPieTooltip />} />
                </PieChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        {/* Bar Chart */}
        <div className="glass-card stat-card" style={{ padding: '1.5rem', minHeight: '300px' }}>
          <h3 style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '1rem', color: 'var(--text-secondary)', fontSize: '1.1rem' }}>
            <BarChart2 size={20} /> 최근 매매 수익률 (%)
          </h3>
          {barData.length === 0 ? (
            <div className="empty-state" style={{ height: '200px', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
              완료된 매매 내역이 없습니다.
            </div>
          ) : (
            <div style={{ height: '250px', width: '100%' }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={barData} margin={{ top: 10, right: 10, left: -20, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.05)" vertical={false} />
                  <XAxis dataKey="name" tick={{ fill: 'var(--text-muted)', fontSize: 12 }} axisLine={false} tickLine={false} />
                  <YAxis tick={{ fill: 'var(--text-muted)', fontSize: 12 }} axisLine={false} tickLine={false} />
                  <Tooltip content={<CustomBarTooltip />} cursor={{ fill: 'rgba(255,255,255,0.05)' }} />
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
            <Activity size={24} className="text-accent" /> 현재 보유 종목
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
                  <th>목표가 (Target)</th>
                  <th>손절가 (Stop)</th>
                  <th>매수 시간 (Time)</th>
                  <th>투자 금액 (Amount)</th>
                </tr>
              </thead>
              <tbody>
                {activeTrades.map(trade => (
                  <tr key={trade.id}>
                    <td>
                      <div className="market-icon">
                        <span className={`badge ${trade.market === 'CRYPTO' ? 'badge-crypto' : 'badge-stock'}`}>
                          {trade.market}
                        </span>
                        <div>
                          <div className="market-symbol">{trade.ticker}</div>
                          <div className="market-name">{trade.name}</div>
                        </div>
                      </div>
                    </td>
                    <td style={{ fontWeight: 600 }}>{formatCurrency(trade.buy_price, trade.market)}</td>
                    <td className="text-success">{formatCurrency(trade.target_price, trade.market)}</td>
                    <td className="text-danger">{formatCurrency(trade.stop_loss, trade.market)}</td>
                    <td className="stat-subtitle">{formatDate(trade.buy_time)}</td>
                    <td>{formatCurrency(trade.investment_amount, trade.market)}</td>
                  </tr>
                ))}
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
                {soldTrades.map(trade => {
                  const pnl = ((trade.sell_price - trade.buy_price) / trade.buy_price) * 100
                  const isWin = pnl > 0
                  
                  return (
                    <tr key={trade.id}>
                      <td>
                        <div className="market-icon">
                          <span className="badge badge-sold">{trade.market}</span>
                          <div>
                            <div className="market-symbol">{trade.ticker}</div>
                            <div className="market-name">{trade.name}</div>
                          </div>
                        </div>
                      </td>
                      <td>
                        <div style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>매수: {formatCurrency(trade.buy_price, trade.market)}</div>
                        <div style={{ fontWeight: 600 }}>매도: {formatCurrency(trade.sell_price, trade.market)}</div>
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
                      <td className="stat-subtitle">{trade.sell_reason || 'Manual/System'}</td>
                      <td className="stat-subtitle">
                        <div>{formatDate(trade.sell_time)}</div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>

    </div>
  )
}

export default App
