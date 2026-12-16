package com.mk.stockadvisor.config;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;

/**
 * 所有 /api/** 请求的访问日志：方法、路径、状态码、耗时。
 * 状态码分级：5xx 用 ERROR（红色高亮），4xx 用 WARN（黄色），其余 INFO。
 */
@Component
public class RequestLoggingFilter extends OncePerRequestFilter {

    private static final Logger log = LoggerFactory.getLogger("HTTP");

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain filterChain) throws ServletException, IOException {
        long t0 = System.currentTimeMillis();
        try {
            filterChain.doFilter(request, response);
        } finally {
            String uri = request.getRequestURI();
            if (uri.startsWith("/api")) {
                String qs = request.getQueryString();
                String full = qs != null ? uri + "?" + qs : uri;
                long cost = System.currentTimeMillis() - t0;
                String line = String.format("%s %s -> %s (%dms)",
                        request.getMethod(), full, response.getStatus(), cost);
                if (response.getStatus() >= 500) {
                    log.error("[接口异常] {}", line);
                } else if (response.getStatus() >= 400) {
                    log.warn("[接口告警] {}", line);
                } else {
                    log.info("{}", line);
                }
            }
        }
    }
}
