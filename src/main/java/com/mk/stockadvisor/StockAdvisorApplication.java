package com.mk.stockadvisor;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

import java.nio.file.Path;
import java.nio.file.Paths;

@SpringBootApplication
@EnableScheduling
public class StockAdvisorApplication {

    public static void main(String[] args) {
        System.setProperty("app.log.dir", resolveDataDir());
        SpringApplication.run(StockAdvisorApplication.class, args);
    }

    /**
     * 日志目录定位：代码/jar 所在位置上溯两级后的 data/ 目录
     * （target/classes -> 项目根 -> data；target/app.jar -> 项目根 -> data），
     * 解析失败回落相对路径 data（由 classpath 决定）。
     */
    private static String resolveDataDir() {
        try {
            Path codeSource = Paths.get(StockAdvisorApplication.class.getProtectionDomain()
                    .getCodeSource().getLocation().toURI());
            Path dir = codeSource.getParent().getParent();
            if (dir != null) {
                return dir.resolve("data").toString();
            }
        } catch (Exception ignore) {
            // 回落到默认
        }
        return "data";
    }
}
