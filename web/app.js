// ==========================================
// 💡 여기에 Supabase 프로젝트 URL과 Anon Key를 넣으세요!
// ==========================================
const SUPABASE_URL = "";
const SUPABASE_KEY = "";

// Supabase 초기화
let supabase = null;
if (SUPABASE_URL && SUPABASE_KEY) {
    supabase = window.supabase.createClient(SUPABASE_URL, SUPABASE_KEY);
} else {
    document.getElementById('setup-warning').style.display = 'block';
}

async function loadDashboard() {
    if (!supabase) return;

    try {
        const { data: trades, error } = await supabase
            .from('trades')
            .select('*')
            .order('buy_time', { ascending: false });

        if (error) throw error;

        let activeCount = 0;
        let winCount = 0;
        let lossCount = 0;
        
        const tbody = document.getElementById('portfolio-body');
        tbody.innerHTML = '';

        if (trades.length === 0) {
            tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;">투자 내역이 없습니다.</td></tr>';
            return;
        }

        trades.forEach(trade => {
            if (trade.status === 'active') activeCount++;
            if (trade.status === 'sold') {
                if (trade.sell_price > trade.buy_price) winCount++;
                else lossCount++;
            }

            const tr = document.createElement('tr');
            
            const badgeClass = trade.status === 'active' ? 'active' : 'sold';
            const badgeText = trade.status === 'active' ? '보유중' : '매도완료';
            
            let pnlHtml = '-';
            let sellPriceText = '-';
            
            if (trade.status === 'sold') {
                const pnl = ((trade.sell_price - trade.buy_price) / trade.buy_price) * 100;
                const pnlClass = pnl > 0 ? 'up' : 'down';
                const sign = pnl > 0 ? '+' : '';
                pnlHtml = `<span class="${pnlClass}">${sign}${pnl.toFixed(2)}%</span>`;
                sellPriceText = trade.sell_price.toLocaleString() + '원';
            }

            tr.innerHTML = `
                <td><strong>${trade.name}</strong></td>
                <td>${trade.buy_price.toLocaleString()}원</td>
                <td><span class="badge ${badgeClass}">${badgeText}</span></td>
                <td>${sellPriceText}</td>
                <td>${pnlHtml}</td>
            `;
            tbody.appendChild(tr);
        });

        document.getElementById('active-count').innerText = activeCount + '개';
        document.getElementById('win-count').innerText = winCount + '번';
        document.getElementById('loss-count').innerText = lossCount + '번';

    } catch (err) {
        console.error("데이터를 불러오는데 실패했습니다.", err);
        document.getElementById('portfolio-body').innerHTML = `<tr><td colspan="5" style="color:var(--danger); text-align:center;">DB 연결 오류: ${err.message}</td></tr>`;
    }
}

if (supabase) {
    loadDashboard();
    // 1분마다 자동 새로고침
    setInterval(loadDashboard, 60000);
}
