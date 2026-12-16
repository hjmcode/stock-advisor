package com.mk.stockadvisor.service;

import com.mk.stockadvisor.model.Candle;
import jakarta.annotation.PostConstruct;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/**
 * 全市场K线缓存常驻刷新器（唯一负责外联更新的后台任务）：
 * 上一轮跑完 → 歇5秒 → 接着下一轮，永续循环。
 * <p>
 * 两个阶段：
 * - 发现阶段（复用CacheWarmupService）：枚举全市场代码段、发现真实股票与新上市标的、
 *   补齐未缓存K线、学习名称——启动后首轮自动执行，此后每12小时重复一次；
 * - 刷新阶段：对已缓存标的逐个增量拉取（含复权漂移检测与全量重拉）。
 * <p>
 * 健壮性设计（保证永不停摆、永不卡死）：
 * 1. 循环体兜底 catch Throwable——任何意外只会退避60秒重试，线程绝不退出；
 * 2. 单标的异常独立捕获计数，不影响整轮其余标的；
 * 3. 每个future限时等待（默认60秒）+ cancel(true)——单个标的卡死不会拖住整轮；
 * 4. 每轮线程池 finally shutdownNow——不泄漏线程；
 * 5. 外联统一过 WAF 冷却门（MarketDataService.withWafGuard）——被腾讯限流时
 *    全局暂停90秒自动恢复，表现为"慢"而非"死"；
 * 6. HTTP本身 5s连接/10s读超时，物理上限封死了单请求耗时。
 * <p>
 * 节奏：默认2并发+800ms/标的间隔 ≈ 2请求/秒，一轮约4500只耗时40分钟左右
 * （等于缓存滚动更新周期），可经 refresh.concurrency / refresh.delay-ms 调整。
 */
@Slf4j
@Service
public class CacheRefreshService {

    @Value("${refresh.concurrency:2}")
    private int concurrency;

    @Value("${refresh.delay-ms:800}")
    private long delayMs;

    @Value("${refresh.symbol-timeout-ms:60000}")
    private long symbolTimeoutMs;

    /** 全市场发现（枚举新上市/补缓存/学名称）间隔，默认12小时 */
    @Value("${refresh.discovery-interval-ms:43200000}")
    private long discoveryIntervalMs;

    private final MarketDataService marketDataService;
    private final CacheWarmupService cacheWarmupService;

    private final AtomicBoolean running = new AtomicBoolean(false);
    private final AtomicLong round = new AtomicLong(0);
    private volatile long lastDiscoveryAt = 0;
    private volatile boolean firstDiscoveryDone = false;

    public CacheRefreshService(MarketDataService marketDataService,
                               CacheWarmupService cacheWarmupService) {
        this.marketDataService = marketDataService;
        this.cacheWarmupService = cacheWarmupService;
    }

    @PostConstruct
    public void start() {
        Thread loop = new Thread(this::loopForever, "cache-refresh");
        loop.setDaemon(true);
        loop.start();
        log.info("[缓存刷新] 常驻刷新任务已启动（并发{}, 间隔{}ms, 单标的限时{}ms）",
                concurrency, delayMs, symbolTimeoutMs);
    }

    public boolean isRunning() {
        return running.get();
    }

    // ---------------------------------------------------------------- 循环
    private void loopForever() {
        sleepQuiet(30_000); // 启动缓冲：等应用就绪、名称缓存加载
        while (true) {
            long waitMs;
            try {
                if (cacheWarmupService.isRunning()) {
                    // 发现阶段运行中：等待其完成（它内部自带健壮性与WAF守卫）
                    waitMs = 30_000;
                } else if (!firstDiscoveryDone
                        || System.currentTimeMillis() - lastDiscoveryAt > discoveryIntervalMs) {
                    // 发现阶段：启动后首轮自动执行；此后每12小时重新枚举（纳入新上市、补学名称）
                    cacheWarmupService.start(true);
                    firstDiscoveryDone = true;
                    lastDiscoveryAt = System.currentTimeMillis();
                    waitMs = 30_000; // 等发现阶段跑完再进入刷新阶段
                } else {
                    doRefreshPass();
                    waitMs = 5_000; // 跑完一轮歇5秒，接着下一轮
                }
            } catch (Throwable t) {
                // 兜底：任何意外（含Error）都不许让循环停摆
                log.warn("[缓存刷新] 本轮意外失败，60秒后继续: {}", String.valueOf(t));
                waitMs = 60_000;
            }
            sleepQuiet(waitMs);
        }
    }

    /**
     * 一轮：对缓存目录全部标的增量刷新（每标的1个轻量请求，WAF冷却门全局兜底）
     */
    private void doRefreshPass() {
        if (!running.compareAndSet(false, true)) {
            return; // 防意外重入
        }
        long t0 = System.currentTimeMillis();
        try {
            List<String> symbols = marketDataService.listCachedSymbols();
            if (symbols.isEmpty()) {
                log.info("[缓存刷新] 缓存目录为空，本轮跳过（等待预热）");
                return;
            }
            int conc = Math.max(1, concurrency);
            AtomicInteger ok = new AtomicInteger(0);
            AtomicInteger fail = new AtomicInteger(0);

            ExecutorService pool = Executors.newFixedThreadPool(conc);
            try {
                List<Future<?>> futures = new ArrayList<>(symbols.size());
                for (String symbol : symbols) {
                    futures.add(pool.submit(() -> refreshOne(symbol, ok, fail)));
                }
                // 限时等待：防单个标的卡死拖住整轮（超时则中断放弃，下轮再来）
                int timeoutCount = 0;
                for (Future<?> f : futures) {
                    try {
                        f.get(symbolTimeoutMs, TimeUnit.MILLISECONDS);
                    } catch (TimeoutException te) {
                        f.cancel(true);
                        timeoutCount++;
                    } catch (Exception ignored) {
                        // 单标的失败已在refreshOne内计数
                    }
                }
                if (timeoutCount > 0) {
                    log.warn("[缓存刷新] {} 个标的超时被中断（下一轮自动重试）", timeoutCount);
                }
            } finally {
                pool.shutdownNow(); // 不泄漏线程：中断剩余排队任务，下一轮重建
            }
            log.info("[缓存刷新] 第{}轮完成: {}只, 成功{}, 失败{}, 耗时{}ms",
                    round.incrementAndGet(), symbols.size(), ok.get(), fail.get(),
                    System.currentTimeMillis() - t0);
            marketDataService.flushNames(); // 名称缓存有新增则落盘
        } finally {
            running.set(false);
        }
    }

    /**
     * 刷新单标的：增量拉取合并（含复权漂移检测与全量重拉）；失败计数不抛出
     */
    private void refreshOne(String symbol, AtomicInteger ok, AtomicInteger fail) {
        try {
            List<Candle> candles = marketDataService.fetchDaily(symbol);
            marketDataService.evictMemoryCache(symbol); // 数千标的不常驻内存
            if (candles.isEmpty()) {
                fail.incrementAndGet();
            } else {
                ok.incrementAndGet();
            }
        } catch (Exception e) {
            fail.incrementAndGet();
            // 失败才打印（单标的），轮级汇总另有一行info
            log.warn("[缓存刷新] 单标的失败 {}: {}", symbol, e.getMessage());
        } finally {
            sleepQuiet(delayMs); // 温和限速
        }
    }

    private void sleepQuiet(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt(); // 恢复中断标记，循环继续
        }
    }
}
