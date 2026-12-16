package com.mk.stockadvisor.config;

import org.springframework.context.annotation.Configuration;
import org.springframework.http.CacheControl;
import org.springframework.web.servlet.config.annotation.ResourceHandlerRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

/**
 * 静态资源缓存策略：页面文件每次向服务器校验新鲜度（协商缓存），
 * 防止浏览器用旧版页面脚本（如旧版"进入页面自动触发扫描"逻辑），
 * 保证 index.html / stats.html 改动后刷新即生效。
 */
@Configuration
public class WebResourceConfig implements WebMvcConfigurer {

    @Override
    public void addResourceHandlers(ResourceHandlerRegistry registry) {
        registry.addResourceHandler("/**")
                .addResourceLocations("classpath:/static/")
                .setCacheControl(CacheControl.noCache());
    }
}
