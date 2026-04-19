"""
Benchmark Reversal Patterns
===========================
Script chạy backtest lần lượt từng cặp pattern nến đảo chiều
và tổng hợp kết quả để so sánh hiệu quả.

Cách sử dụng:
    python src/benchmark_patterns.py

Output:
    - Console: Bảng so sánh kết quả các pattern
"""

from pathlib import Path
from typing import List, Dict, Any
import pandas as pd
from tqdm import tqdm

# Import strategy components
from src.strategy import Config, Strategy, STRATEGY_NAME, build_strategy_config
from src.backtest.statistics import TradeSimulator, generate_summary_report
from src.config import load_backtest_config, load_strategy_config
from src.indicators.reversal_patterns import PATTERN_PAIR_NAMES, validate_pattern_ids, get_pattern_name


# ==============================================================================
# CONFIGURATION
# ==============================================================================

# Danh sách pattern IDs cần test (1-10, bỏ 5 vì đã remove)
# Nếu muốn benchmark "all patterns", thêm ID 0 vào danh sách
PATTERN_IDS_TO_TEST = [1, 2, 3, 4, 6, 7, 8, 9, 10]

# Folders
DEFAULT_DATA_FOLDER = "res/data"
DEFAULT_OUTPUT_FOLDER = "res/output"
DEFAULT_REPORT_FOLDER = "res/report"


# ==============================================================================
# HELPER FUNCTIONS
# ==============================================================================

def load_data(file_path: str) -> pd.DataFrame:
    """Load CSV data"""
    df = pd.read_csv(file_path)
    df['Time'] = pd.to_datetime(df['Time'])
    df.columns = df.columns.str.strip()
    return df


def get_symbol_from_filename(filename: str) -> str:
    """Extract symbol name from filename"""
    return filename.replace('.csv', '')


def create_config_with_pattern(pattern_ids: List[int]) -> Config:
    """Create Config with specific pattern IDs"""
    data_config = load_backtest_config(include_strategy=False)
    strategy_config = load_strategy_config()
    
    data_folder = data_config.get('folder_path', DEFAULT_DATA_FOLDER)
    output_folder = data_config.get('output_folder', DEFAULT_OUTPUT_FOLDER)

    raw_signal_timeframe = strategy_config.get('signal_timeframe', '5m')
    if isinstance(raw_signal_timeframe, list):
        signal_timeframe = next((str(tf).strip() for tf in raw_signal_timeframe if str(tf).strip()), '5m')
    else:
        signal_timeframe = str(raw_signal_timeframe).strip() or '5m'

    entry_timeframe = str(strategy_config.get('entry_timeframe', '1m')).strip() or '1m'

    config = build_strategy_config(
        data_folder=str(data_folder),
        output_folder=str(output_folder),
        strategy_config=strategy_config,
        overrides={
            'signal_timeframe': signal_timeframe,
            'entry_timeframe': entry_timeframe,
            'require_reversal_pattern': True,
            'enable_simple_reversal': False,
        },
    )
    config.reversal_pattern_ids = list(pattern_ids)
    
    return config


def calculate_trade_pnl(trade) -> float:
    """Tính PnL cho một trade dựa trên entry/exit price"""
    if trade.exit_price is None or trade.result == 'OPEN':
        return 0.0
    
    if trade.trade_type == 'LONG':
        return trade.exit_price - trade.entry_price
    else:  # SHORT
        return trade.entry_price - trade.exit_price


def calculate_trade_sl_percent(trade) -> float:
    """Tính khoảng cách stop loss theo phần trăm từ entry price"""
    if trade.entry_price <= 0:
        return 0.0
    return abs(trade.entry_price - trade.stop_loss) / trade.entry_price * 100


def run_backtest_for_pattern(pattern_id: int, csv_files: List[Path]) -> Dict[str, Any]:
    """
    Chạy backtest cho một pattern ID cụ thể.
    
    Returns:
        Dict chứa kết quả tổng hợp
    """
    # Tạo config với pattern ID
    config = create_config_with_pattern([pattern_id])
    
    # Initialize strategy and simulator
    strategy = Strategy(config)
    simulator = TradeSimulator(config)
    
    all_trades = []
    total_signals = 0
    
    # Process từng file
    for csv_file in csv_files:
        symbol = get_symbol_from_filename(csv_file.name)
        df = load_data(str(csv_file))
        
        # Generate signals
        signals = strategy.generate_signals(df, symbol)
        total_signals += len(signals)
        
        # Simulate trades
        trades = simulator.simulate(signals, df)
        all_trades.extend(trades)
    
    # Tính toán metrics
    total_trades = len(all_trades)
    
    if total_trades == 0:
        return {
            'pattern_id': pattern_id,
            'pattern_name': get_pattern_name(pattern_id),
            'total_signals': total_signals,
            'total_trades': 0,
            'wins': 0,
            'losses': 0,
            'win_rate': 0.0,
            'avg_sl_percent': 0.0,
            'total_pnl': 0.0,
            'avg_pnl': 0.0,
            'profit_factor': 0.0,
            'max_win': 0.0,
            'max_loss': 0.0,
        }
    
    # Tính PnL cho từng trade
    pnls = [calculate_trade_pnl(t) for t in all_trades]
    sl_percentages = [calculate_trade_sl_percent(t) for t in all_trades if t.entry_price > 0]
    
    wins = sum(1 for t in all_trades if t.result == 'WIN')
    losses = sum(1 for t in all_trades if t.result == 'LOSS')
    win_rate = (wins / total_trades) * 100 if total_trades > 0 else 0
    avg_sl_percent = sum(sl_percentages) / len(sl_percentages) if sl_percentages else 0
    
    total_pnl = sum(pnls)
    avg_pnl = total_pnl / total_trades if total_trades > 0 else 0
    
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')
    
    max_win = max(pnls) if pnls else 0
    max_loss = min(pnls) if pnls else 0
    
    return {
        'pattern_id': pattern_id,
        'pattern_name': get_pattern_name(pattern_id),
        'total_signals': total_signals,
        'total_trades': total_trades,
        'wins': wins,
        'losses': losses,
        'win_rate': win_rate,
        'avg_sl_percent': avg_sl_percent,
        'total_pnl': total_pnl,
        'avg_pnl': avg_pnl,
        'profit_factor': profit_factor,
        'max_win': max_win,
        'max_loss': max_loss,
    }


def print_results_table(results: List[Dict[str, Any]]):
    """In bảng kết quả ra console"""
    
    # Header
    print("\n" + "=" * 112)
    print("BENCHMARK RESULTS - REVERSAL PATTERNS")
    print("=" * 112)
    
    # Column headers
    print(f"{'ID':<4} {'Pattern Name':<22} {'Signals':<8} {'Trades':<8} {'Wins':<6} {'Losses':<8} {'Win%':<8} {'Avg SL%':<10} {'PnL':<12} {'PF':<8}")
    print("-" * 112)
    
    # Sort by win_rate descending
    sorted_results = sorted(results, key=lambda x: x['win_rate'], reverse=True)
    
    for r in sorted_results:
        pf_str = f"{r['profit_factor']:.2f}" if r['profit_factor'] != float('inf') else "∞"
        print(f"{r['pattern_id']:<4} {r['pattern_name']:<22} {r['total_signals']:<8} {r['total_trades']:<8} "
              f"{r['wins']:<6} {r['losses']:<8} {r['win_rate']:<7.2f}% {r['avg_sl_percent']:<9.2f}% ${r['total_pnl']:<11.2f} {pf_str:<8}")
    
    print("-" * 112)
    
    # Best performers
    if sorted_results and sorted_results[0]['total_trades'] > 0:
        best = sorted_results[0]
        print(f"\n🏆 Best Win Rate: {best['pattern_name']} ({best['win_rate']:.2f}%)")
    
    # Best PnL
    best_pnl = max(results, key=lambda x: x['total_pnl'])
    if best_pnl['total_pnl'] > 0:
        print(f"💰 Best PnL: {best_pnl['pattern_name']} (${best_pnl['total_pnl']:.2f})")
    
    # Best Profit Factor
    valid_pf = [r for r in results if r['profit_factor'] > 0 and r['profit_factor'] != float('inf')]
    if valid_pf:
        best_pf = max(valid_pf, key=lambda x: x['profit_factor'])
        print(f"📊 Best Profit Factor: {best_pf['pattern_name']} ({best_pf['profit_factor']:.2f})")





# ==============================================================================
# MAIN EXECUTION
# ==============================================================================

def main():
    """Main execution function"""
    print("=" * 60)
    print(f"Pattern Benchmark - {STRATEGY_NAME}")
    print("=" * 60)
    
    # Load config để lấy data folder
    data_config = load_backtest_config(include_strategy=False)
    data_folder = data_config.get('folder_path', DEFAULT_DATA_FOLDER)
    report_folder = data_config.get('report_folder', DEFAULT_REPORT_FOLDER)
    
    # Tìm CSV files
    data_dir = Path(data_folder)
    csv_files = list(data_dir.glob("*.csv"))
    
    if not csv_files:
        print(f"\n❌ No CSV files found in {data_folder}")
        return
    
    print(f"\n📂 Data folder: {data_folder}")
    print(f"📊 Found {len(csv_files)} data file(s)")
    print("⚙️ Benchmark mode: require_reversal_pattern=True, enable_simple_reversal=False")
    validated_pattern_ids = validate_pattern_ids(PATTERN_IDS_TO_TEST)
    print(f"🔢 Testing {len(validated_pattern_ids)} pattern(s): {list(validated_pattern_ids)}")
    print("-" * 60)
    
    # Chạy benchmark cho từng pattern
    results = []
    
    for pattern_id in tqdm(validated_pattern_ids, desc="Benchmarking patterns", unit="pattern"):
        pid = int(pattern_id)
        pattern_name = get_pattern_name(pid)
        tqdm.write(f"  Testing: [{pid}] {pattern_name}")
        
        result = run_backtest_for_pattern(pid, csv_files)
        results.append(result)
        
        tqdm.write(
            f"    → {result['total_trades']} trades, {result['win_rate']:.1f}% win rate, "
            f"avg SL {result['avg_sl_percent']:.2f}%"
        )
    
    # In bảng kết quả
    print_results_table(results)
    
    print("\n✅ Benchmark completed!")


if __name__ == "__main__":
    main()
