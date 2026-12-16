[Console]::OutputEncoding = [Text.Encoding]::UTF8
function Check($file, $patterns, $label) {
    if (-not (Test-Path $file)) { Write-Host ($label + ': FILE NOT FOUND'); return }
    $c = Get-Content $file -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
    if ($null -eq $c) { Write-Host ($label + ': READ FAIL'); return }
    foreach ($p in $patterns) {
        $found = $c.Contains($p)
        Write-Host ($label + ' [' + $p.Substring(0, [Math]::Min(30, $p.Length)) + '] -> ' + $(if ($found) {'OK'} else {'REVERTED!'}))
    }
}
$idx = 'c:/code/stock-advisor/src/main/resources/static/index.html'
Check $idx @('A组内：买点日期逆序', 'metaBar', 'screenerPanel', 'showSignalReason', '买点依据', 'sigByIndex', 'applyMetaFilter', 'matchMetaFilter', '成交量', 'fmtV', '等份额', '第一笔金额') 'index.html'
$scan = 'c:/code/stock-advisor/src/main/java/com/mk/stockadvisor/service/ScanService.java'
Check $scan @('buyGrade', 'int barsSince, String grade', 'IndicatorService indicatorService') 'ScanService.java'
$ss = 'c:/code/stock-advisor/src/main/java/com/mk/stockadvisor/service/SignalStatsService.java'
Check $ss @('lastBuyGrade', 'buyGrade(i, close, ma20, ma60, rsi)', 'String name, List<Candle> candles') 'SignalStatsService.java'
$fs = 'c:/code/stock-advisor/src/main/java/com/mk/stockadvisor/service/FollowStatsService.java'
Check $fs @('RoundP', 'GradeAgg', 'grades.computeIfAbsent') 'FollowStatsService.java'
$ms = 'c:/code/stock-advisor/src/main/java/com/mk/stockadvisor/service/StockMetaService.java'
Check $ms @('plate', 'GP-A', 'proxy.finance.qq.com', 'lastRunAt') 'StockMetaService.java'
$md = 'c:/code/stock-advisor/src/main/java/com/mk/stockadvisor/service/MarketDataService.java'
Check $md @('appendTodayFromQuote', 'qt行情兜底', 'latestTradeDate', 'isPageRequestThread') 'MarketDataService.java'
# target/classes 的编码与同步状态
$dst = 'c:/code/stock-advisor/target/classes/static/index.html'
if (Test-Path $dst) {
    $bytes = [IO.File]::ReadAllBytes($dst)
    $t = [regex]::Match([Text.Encoding]::UTF8.GetString($bytes[0..3000]), '<title>[^<]*</title>')
    $utf8ok = $t.Value -notmatch '\uFFFD'
    Write-Host ('target index.html: size=' + $bytes.Length + ' utf8ok=' + $utf8ok)
    $h1 = (Get-FileHash $idx -Algorithm MD5).Hash
    $h2 = (Get-FileHash $dst -Algorithm MD5).Hash
    Write-Host ('src==target : ' + ($h1 -eq $h2))
} else { Write-Host 'target index.html: NOT FOUND' }
