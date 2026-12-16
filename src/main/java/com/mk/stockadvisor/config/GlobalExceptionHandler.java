package com.mk.stockadvisor.config;

import lombok.extern.slf4j.Slf4j;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.resource.NoResourceFoundException;

import java.util.Map;

/**
 * 全局兜底异常处理：未捕获异常以 ERROR 级打印完整堆栈（控制台红色高亮），
 * 并向前端返回统一 JSON 错误，避免 500 白板页。
 */
@Slf4j
@RestControllerAdvice
public class GlobalExceptionHandler {

    /** 静态资源不存在（浏览器自动请求 /favicon.ico 等）：安静返回404，不记ERROR刷屏 */
    @ExceptionHandler(NoResourceFoundException.class)
    public ResponseEntity<Void> handleNoResource(NoResourceFoundException e) {
        return ResponseEntity.status(HttpStatus.NOT_FOUND).build();
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<Map<String, String>> handleUnexpected(Exception e) {
        log.error("[服务异常] 未捕获异常: {}", e.getMessage(), e);
        return ResponseEntity.status(500)
                .body(Map.of("error", "服务内部异常: " + e.getMessage()));
    }
}
