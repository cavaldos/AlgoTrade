import sys
import os
import argparse
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from datetime import datetime, timedelta, timezone
from src.live.bybit.exchange import get_exchange, format_symbol


def get_order_history(
    symbol: str = None,
    limit: int = 50,
    days: int = 7,
    order_status: str = 'Filled',
) -> list:
    """
    Lấy lịch sử orders (Order History API).
    Trả về orderId của lệnh MỞ position (opening order).
    
    Args:
        symbol: Symbol cụ thể (optional, None = tất cả)
        limit: Số lượng records tối đa
        days: Số ngày lấy history (mặc định 7 ngày, max 7 per request)
        order_status: Trạng thái order (Filled, Cancelled, PartiallyFilled, etc.)
    
    Returns:
        list: Danh sách orders với orderId gốc
    """
    exchange = get_exchange()
    
    all_records = []
    now = datetime.now(timezone.utc)
    
    chunks = (days + 6) // 7
    
    for i in range(chunks):
        chunk_end = now - timedelta(days=i * 7)
        chunk_start = now - timedelta(days=min((i + 1) * 7, days))
        
        if i == chunks - 1:
            chunk_start = now - timedelta(days=days)
        
        end_time = int(chunk_end.timestamp() * 1000)
        start_time = int(chunk_start.timestamp() * 1000)
        
        params = {
            'category': 'linear',
            'limit': min(limit, 50),
            'startTime': start_time,
            'endTime': end_time,
            'orderStatus': order_status,
        }
        
        if symbol:
            formatted = format_symbol(symbol)
            api_symbol = formatted.replace('/', '').replace(':USDT', '')
            params['symbol'] = api_symbol
        
        try:
            cursor = None
            while True:
                if cursor:
                    params['cursor'] = cursor
                
                result = exchange.privateGetV5OrderHistory(params)
                
                if str(result.get('retCode')) != '0':
                    print(f"Error: {result.get('retMsg')}")
                    break
                
                records = result.get('result', {}).get('list', [])
                all_records.extend(records)
                
                cursor = result.get('result', {}).get('nextPageCursor')
                if not cursor or len(all_records) >= limit:
                    break
                    
        except Exception as e:
            print(f"Error fetching order history: {e}")
    
    all_records.sort(key=lambda x: int(x.get('createdTime', 0)), reverse=True)
    
    return all_records[:limit]


def get_closed_pnl_history(
    symbol: str = None,
    limit: int = 50,
    days: int = 7,
) -> list:
    """
    Lấy lịch sử giao dịch đã đóng với PnL (Realized P&L).
    
    Args:
        symbol: Symbol cụ thể (optional, None = tất cả)
        limit: Số lượng records tối đa
        days: Số ngày lấy history (mặc định 7 ngày, max 7 per request)
    
    Returns:
        list: Danh sách các giao dịch đã đóng với PnL
    """
    exchange = get_exchange()
    
    all_records = []
    now = datetime.now(timezone.utc)
    
    chunks = (days + 6) // 7
    
    for i in range(chunks):
        chunk_end = now - timedelta(days=i * 7)
        chunk_start = now - timedelta(days=min((i + 1) * 7, days))
        
        if i == chunks - 1:
            chunk_start = now - timedelta(days=days)
        
        end_time = int(chunk_end.timestamp() * 1000)
        start_time = int(chunk_start.timestamp() * 1000)
        
        params = {
            'category': 'linear',
            'limit': min(100, limit),
            'startTime': start_time,
            'endTime': end_time,
        }
        
        if symbol:
            formatted = format_symbol(symbol)
            api_symbol = formatted.replace('/', '').replace(':USDT', '')
            params['symbol'] = api_symbol
        
        try:
            cursor = None
            while True:
                if cursor:
                    params['cursor'] = cursor
                
                result = exchange.privateGetV5PositionClosedPnl(params)
                
                if str(result.get('retCode')) != '0':
                    print(f"Error: {result.get('retMsg')}")
                    break
                
                records = result.get('result', {}).get('list', [])
                all_records.extend(records)
                
                cursor = result.get('result', {}).get('nextPageCursor')
                if not cursor or len(all_records) >= limit:
                    break
                    
        except Exception as e:
            print(f"Error fetching closed PnL: {e}")
    
    all_records.sort(key=lambda x: int(x.get('createdTime', 0)), reverse=True)
    
    return all_records[:limit]


def generate_trade_report(symbol: str = None, limit: int = 200, days: int = 30):
    """
    Tạo báo cáo PnL + Win/Loss stats, lưu vào file markdown.
    Console chỉ in phần tổng hợp.
    """
    records = get_closed_pnl_history(symbol=symbol, limit=limit, days=days)
    
    if not records:
        print("Không có lịch sử giao dịch nào.")
        return
    
    report_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))), 'res', 'report')
    os.makedirs(report_dir, exist_ok=True)
    report_path = os.path.join(report_dir, 'trade_history.md')
    
    lines = []
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    lines.append(f"# Trade History Report")
    lines.append(f"> Generated: {now_str} | Period: {days} days | Records: {len(records)}\n")
    
    # --- PnL History Table ---
    lines.append("## PnL History\n")
    lines.append("```")
    lines.append(f"{'Order ID':<40} {'Symbol':<12} {'Side':<6} {'Entry Price':>14} {'Exit Price':>14} {'Qty':>12} {'PnL (USDT)':>14} {'Time':<20}")
    lines.append("-" * 140)
    
    total_pnl = 0.0
    stats = {}
    
    for record in records:
        symbol_name = record.get('symbol', '')
        close_side = record.get('side', '').upper()
        if close_side == 'BUY':
            side = 'SELL'
        elif close_side == 'SELL':
            side = 'BUY'
        else:
            side = close_side
        
        entry_price = float(record.get('avgEntryPrice', 0))
        exit_price = float(record.get('avgExitPrice', 0))
        qty = float(record.get('qty', 0))
        closed_pnl = float(record.get('closedPnl', 0))
        total_pnl += closed_pnl
        
        order_id = record.get('orderId', '')
        created_time = int(record.get('createdTime', 0))
        time_str = datetime.fromtimestamp(created_time / 1000).strftime('%Y-%m-%d %H:%M:%S')
        
        pnl_mark = '+' if closed_pnl >= 0 else ''
        lines.append(f"{order_id:<40} {symbol_name:<12} {side:<6} {entry_price:>14.4f} {exit_price:>14.4f} {qty:>12.4f} {closed_pnl:>+14.4f} {time_str:<20}")
        
        # Build stats
        if symbol_name not in stats:
            stats[symbol_name] = {
                'win': 0, 'loss': 0, 'total': 0,
                'total_pnl': 0.0, 'win_pnl': 0.0, 'loss_pnl': 0.0,
                'max_win': 0.0, 'max_loss': 0.0,
            }
        s = stats[symbol_name]
        s['total'] += 1
        s['total_pnl'] += closed_pnl
        if closed_pnl >= 0:
            s['win'] += 1
            s['win_pnl'] += closed_pnl
            s['max_win'] = max(s['max_win'], closed_pnl)
        else:
            s['loss'] += 1
            s['loss_pnl'] += closed_pnl
            s['max_loss'] = min(s['max_loss'], closed_pnl)
    
    lines.append("-" * 140)
    lines.append(f"{'TOTAL PnL:':<86} {total_pnl:>+14.4f}    Trades: {len(records)}")
    lines.append("```\n")
    
    # --- Win/Loss Stats Table ---
    sorted_symbols = sorted(stats.items(), key=lambda x: x[1]['total_pnl'], reverse=True)
    
    lines.append("## Win/Loss Stats by Symbol\n")
    lines.append("```")
    lines.append(f"{'Symbol':<15} {'Total':>6} {'Win':>6} {'Loss':>6} {'Win Rate':>10} {'Total PnL':>14} {'Avg PnL':>12} {'Avg Win':>12} {'Avg Loss':>12} {'Max Win':>12} {'Max Loss':>12}")
    lines.append("-" * 130)
    
    grand_total = grand_win = grand_loss = 0
    grand_pnl = 0.0
    
    # Console header
    print(f"\n{'=' * 150}")
    print(f"{'Symbol':<15} {'Total':<8} {'Win':<8} {'Loss':<8} {'Win Rate':<10} {'Total PnL':<15} {'Avg PnL':<12} {'Avg Win':<12} {'Avg Loss':<12} {'Max Win':<12} {'Max Loss':<12}")
    print("=" * 150)
    
    for sym, s in sorted_symbols:
        win_rate = (s['win'] / s['total'] * 100) if s['total'] > 0 else 0
        avg_pnl = s['total_pnl'] / s['total'] if s['total'] > 0 else 0
        avg_win = s['win_pnl'] / s['win'] if s['win'] > 0 else 0
        avg_loss = s['loss_pnl'] / s['loss'] if s['loss'] > 0 else 0
        
        # Markdown
        lines.append(f"{sym:<15} {s['total']:>6} {s['win']:>6} {s['loss']:>6} {win_rate:>9.1f}% {s['total_pnl']:>+14.4f} {avg_pnl:>+12.4f} {avg_win:>+12.4f} {avg_loss:>+12.4f} {s['max_win']:>+12.4f} {s['max_loss']:>+12.4f}")
        
        # Console
        pnl_color = '\033[92m' if s['total_pnl'] >= 0 else '\033[91m'
        wr_color = '\033[92m' if win_rate >= 50 else '\033[91m'
        reset = '\033[0m'
        print(f"{sym:<15} {s['total']:<8} {s['win']:<8} {s['loss']:<8} "
              f"{wr_color}{win_rate:<9.1f}%{reset} "
              f"{pnl_color}{s['total_pnl']:<+15.4f}{reset} "
              f"{avg_pnl:<+12.4f} \033[92m{avg_win:<+12.4f}\033[0m \033[91m{avg_loss:<+12.4f}\033[0m "
              f"\033[92m{s['max_win']:<+12.4f}\033[0m "
              f"\033[91m{s['max_loss']:<+12.4f}\033[0m")
        
        grand_total += s['total']
        grand_win += s['win']
        grand_loss += s['loss']
        grand_pnl += s['total_pnl']
    
    grand_wr = (grand_win / grand_total * 100) if grand_total > 0 else 0
    grand_avg = grand_pnl / grand_total if grand_total > 0 else 0
    
    # Markdown total
    lines.append("-" * 130)
    lines.append(f"{'TỔNG':<15} {grand_total:>6} {grand_win:>6} {grand_loss:>6} {grand_wr:>9.1f}% {grand_pnl:>+14.4f} {grand_avg:>+12.4f}")
    lines.append(f"\nSố symbols: {len(stats)} | Tổng lệnh: {len(records)} | Thời gian: {days} ngày")
    lines.append("```\n")
    
    # Console total
    print("=" * 150)
    pnl_color = '\033[92m' if grand_pnl >= 0 else '\033[91m'
    wr_color = '\033[92m' if grand_wr >= 50 else '\033[91m'
    reset = '\033[0m'
    print(f"{'TỔNG':<15} {grand_total:<8} {grand_win:<8} {grand_loss:<8} "
          f"{wr_color}{grand_wr:<9.1f}%{reset} "
          f"{pnl_color}{grand_pnl:<+15.4f}{reset} "
          f"{grand_avg:<+12.4f}")
    print(f"Số symbols: {len(stats)} | Tổng lệnh: {len(records)} | Thời gian: {days} ngày")
    print("=" * 150)
    
    # Write to file
    with open(report_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print(f"Report saved: {report_path}\n")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Trade History Report')
    parser.add_argument('-l', '--limit', type=int, default=100, help='Số lượng records (default: 100)')
    parser.add_argument('-d', '--days', type=int, default=30, help='Số ngày (default: 30)')
    parser.add_argument('-s', '--symbol', type=str, default=None, help='Symbol cụ thể (default: tất cả)')
    args = parser.parse_args()
    generate_trade_report(symbol=args.symbol, limit=args.limit, days=args.days)
