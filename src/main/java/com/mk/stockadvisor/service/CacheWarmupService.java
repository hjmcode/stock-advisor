package com.mk.stockadvisor.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mk.stockadvisor.model.Candle;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 全市场K线缓存预热器：手动一次性触发（非定时任务），后台慢跑。
 * <p>
 * 流程：
 * 1. 枚举沪深A股代码段（沪主板600/601/603/605、深主板000~003、创业板300~302；科创板688按需排除），
 *    用腾讯批量名称接口探测真实存在的股票（无效代码不返回条目）；名称含"退"的剔除；
 * 2. 清单落盘 data/stock-list.json 复用，refreshList=true 可强制重新枚举（纳入新上市股票）；
 * 3. 已有缓存文件的标的自动跳过 → 中断/重启后再点一次即断点续跑；
 * 4. 并发+每标的限速温和拉取，复用 fetchDaily 的全量/增量/复权校验/落盘链路；
 * 5. 进度经 /api/cache/warmup 查询，可随时停止。
 * <p>
 * 规模提示：约5400只，4并发+400ms限速、每只2请求，约20~40分钟跑完（遇WAF限流自动冷却会稍慢）；
 * 磁盘占用约500MB（5年K线×5400文件）。
 */
@Slf4j
@Service
public class CacheWarmupService {

    private static final DateTimeFormatter TS = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

    /** A股代码段：沪主板、深主板、创业板（上交所主板+深交所主板+创业板；科创板688已排除，不含北交所） */
    private static final String[][] CODE_RANGES = {
            {"600000", "601999"},   // 沪主板 600/601
            {"603000", "603999"},   // 沪主板 603
            {"605000", "605999"},   // 沪主板 605
            {"000001", "003999"},   // 深主板 000/001/002/003
            {"300000", "302999"}    // 创业板 300/301/302
    };

    private final MarketDataService marketDataService;
    private final ObjectMapper objectMapper = new ObjectMapper();

    @Value("${warmup.concurrency:4}")
    private int concurrency;

    @Value("${warmup.delay-ms:150}")
    private long delayMs;

    private final AtomicBoolean running = new AtomicBoolean(false);
    private volatile boolean stopRequested = false;
    private final AtomicInteger done = new AtomicInteger();
    private final AtomicInteger success = new AtomicInteger();
    private final AtomicInteger failed = new AtomicInteger();
    private final AtomicInteger skipped = new AtomicInteger();
    private volatile int total = 0;
    private volatile String current = "";
    private volatile String startedAt = "";
    private volatile String finishedAt = "";
    private final List<String> recentErrors = Collections.synchronizedList(new ArrayList<>());

    public CacheWarmupService(MarketDataService marketDataService) {
        this.marketDataService = marketDataService;
    }

    /**
     * 手动触发预热（异步后台慢跑）。已在预热中返回 false。
     */
    public boolean start(boolean refreshList) {
        if (!running.compareAndSet(false, true)) {
            return false;
        }
        Thread worker = new Thread(() -> doWarmup(refreshList), "cache-warmup");
        worker.setDaemon(true);
        worker.start();
        return true;
    }

    /**
     * 请求停止（当前标的跑完后线程池快速收尾）
     */
    public void requestStop() {
        stopRequested = true;
    }

    public boolean isRunning() {
        return running.get();
    }

    /**
     * 预热进度
     */
    public Map<String, Object> status() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("running", running.get());
        m.put("stopRequested", stopRequested);
        m.put("total", total);
        m.put("done", done.get());
        m.put("success", success.get());
        m.put("failed", failed.get());
        m.put("skipped", skipped.get());
        m.put("current", current);
        m.put("startedAt", startedAt);
        m.put("finishedAt", finishedAt);
        m.put("recentErrors", List.copyOf(recentErrors));
        return m;
    }

    // ---------------------------------------------------------------- 核心
    private void doWarmup(boolean refreshList) {
        try {
            resetCounters();
            startedAt = LocalDateTime.now().format(TS);
            log.info("[预热] 开始（refreshList={}）", refreshList);

            // 1. 股票清单：优先复用落盘文件
            List<SymbolName> all = refreshList ? null : loadListFile();
            if (all == null) {
                all = discoverSymbols();
                saveListFile(all);
            }
            log.info("[预热] 股票清单 {} 只（沪主板/深主板/创业板）", all.size());

            // 2. 待预热队列：已有缓存文件的跳过（断点续跑）
            Set<String> cached = new HashSet<>(marketDataService.listCachedSymbols());
            List<SymbolName> targets = all.stream()
                    .filter(sn -> !cached.contains(sn.symbol()))
                    .toList();
            total = targets.size();
            skipped.set(all.size() - total);
            log.info("[预热] 目标 {} 只，已有缓存跳过 {} 只", total, skipped.get());
            if (total == 0) {
                log.info("[预热] 全部已缓存，无需处理");
                return;
            }

            // 3. 并发慢跑
            ExecutorService pool = Executors.newFixedThreadPool(Math.max(1, concurrency));
            try {
                List<Future<?>> futures = new ArrayList<>(total);
                for (SymbolName sn : targets) {
                    futures.add(pool.submit(() -> warmOne(sn)));
                }
                for (Future<?> f : futures) {
                    try {
                        f.get();
                    } catch (Exception ignored) {
                        // 单标的失败已计入failed
                    }
                }
            } finally {
                pool.shutdown();
            }
            log.info("[预热] 结束：成功 {}，失败 {}，停止请求={}", success.get(), failed.get(), stopRequested);
            marketDataService.flushNames(); // 预热枚举到的名称统一落盘
        } finally {
            running.set(false);
            finishedAt = LocalDateTime.now().format(TS);
        }
    }

    /**
     * 预热单标的：复用 fetchDaily 全链路（含复权漂移检测与校验），完事逐出内存
     */
    private void warmOne(SymbolName sn) {
        if (stopRequested) {
            return;
        }
        String symbol = sn.symbol();
        current = symbol;
        try {
            marketDataService.putName(symbol, sn.name()); // 枚举时已获名称，免二次查询
            List<Candle> candles = marketDataService.fetchDaily(symbol);
            marketDataService.evictMemoryCache(symbol);   // 5000+标的不常驻内存
            if (candles.isEmpty()) {
                failed.incrementAndGet();
                addError(symbol + " " + sn.name() + " 无数据");
            } else {
                success.incrementAndGet();
            }
        } catch (Exception e) {
            failed.incrementAndGet();
            addError(symbol + " " + sn.name() + " " + e.getMessage());
        } finally {
            int d = done.incrementAndGet();
            if (d % 100 == 0) {
                log.info("[预热] 进度 {}/{}（成功{} 失败{}），最近 {} {}",
                        d, total, success.get(), failed.get(), current, sn.name());
            }
            sleepQuiet(delayMs); // 温和限速
        }
    }

    // ---------------------------------------------------------------- 股票清单
    /**
     * 枚举全部代码段并批量探测：腾讯名称接口对无效代码不返回条目，返回即为真实股票
     */
    private List<SymbolName> discoverSymbols() {
        List<String> candidates = new ArrayList<>();
        for (String[] range : CODE_RANGES) {
            int lo = Integer.parseInt(range[0]);
            int hi = Integer.parseInt(range[1]);
            for (int c = lo; c <= hi; c++) {
                candidates.add(String.format("%06d", c));
            }
        }
        log.info("[预热] 枚举候选代码 {} 个，批量探测真实股票", candidates.size());
        Map<String, String> names = marketDataService.fetchNamesBatch(candidates);
        List<SymbolName> list = new ArrayList<>(names.size());
        for (Map.Entry<String, String> e : names.entrySet()) {
            String name = e.getValue();
            if (name.contains("退") || name.contains("PT")) {
                continue; // 退市/长期停牌剔除
            }
            list.add(new SymbolName(e.getKey(), name));
        }
        list.sort(Comparator.comparing(SymbolName::symbol));
        return list;
    }

    private Path listFile() {
        return marketDataService.dataDir().resolve("stock-list.json");
    }

    private List<SymbolName> loadListFile() {
        try {
            Path file = listFile();
            if (Files.exists(file)) {
                List<SymbolName> list = objectMapper.readValue(Files.readString(file, StandardCharsets.UTF_8),
                        new TypeReference<List<SymbolName>>() {});
                log.info("[预热] 复用股票清单文件 {} 只", list.size());
                return list;
            }
        } catch (Exception e) {
            log.warn("load stock list failed, cause: {}", e.getMessage());
        }
        return null;
    }

    private void saveListFile(List<SymbolName> list) {
        try {
            Path file = listFile();
            Files.createDirectories(file.getParent());
            Files.writeString(file, objectMapper.writerWithDefaultPrettyPrinter()
                    .writeValueAsString(list), StandardCharsets.UTF_8);
        } catch (Exception e) {
            log.warn("save stock list failed, cause: {}", e.getMessage());
        }
    }

    private void resetCounters() {
        stopRequested = false;
        done.set(0);
        success.set(0);
        failed.set(0);
        skipped.set(0);
        total = 0;
        current = "";
        finishedAt = "";
        recentErrors.clear();
    }

    private void addError(String msg) {
        if (recentErrors.size() < 50) {
            recentErrors.add(msg);
        }
    }

    private void sleepQuiet(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    // ---------------------------------------------------------------- 模型
    public record SymbolName(String symbol, String name) {
    }
}
