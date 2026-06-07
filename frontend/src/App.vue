<script setup lang="ts">
import { useRoute, useRouter } from "vue-router";

const router = useRouter();
const route = useRoute();

const menuItems = [
  { index: "/import", label: "模拟数据测试导入" },
  { index: "/overview", label: "托盘总览" },
  { index: "/offline-optimization", label: "齐套批量离线优化" },
  { index: "/online-merge", label: "托盘在线合并" },
  { index: "/calibration", label: "托盘容量标定" },
];

function onSelect(index: string) {
  router.push(index);
}
</script>

<template>
  <el-container class="app-shell">
    <el-aside width="240px" class="app-sidebar">
      <div class="brand-block">
        <div class="brand-title">SmartPalletizer</div>
        <div class="brand-subtitle">明珠电气立体仓库智能组盘优化</div>
      </div>
      <el-menu :default-active="route.path" class="app-menu" @select="onSelect">
        <el-menu-item v-for="item in menuItems" :key="item.index" :index="item.index">
          {{ item.label }}
        </el-menu-item>
      </el-menu>
    </el-aside>
    <el-container>
      <el-header class="app-header">
        <div class="header-title">仓库操作台</div>
        <div class="header-note">让组盘更加智能</div>
      </el-header>
      <el-main>
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
}

.app-sidebar {
  background: #111827;
  color: #ffffff;
  padding: 16px 0;
}

.brand-block {
  padding: 0 20px 20px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}

.brand-title {
  font-size: 24px;
  font-weight: 700;
  margin-bottom: 8px;
}

.brand-subtitle {
  color: #cbd5e1;
  font-size: 13px;
}

.app-menu {
  border-right: none;
  margin-top: 12px;
}

:deep(.el-menu) {
  background: transparent;
}

:deep(.el-menu-item) {
  color: #e5e7eb;
  height: 52px;
  font-size: 16px;
}

:deep(.el-menu-item.is-active) {
  color: #111827;
  background: #fbbf24;
}

.app-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #ffffff;
  border-bottom: 1px solid #e5e7eb;
}

.header-title {
  font-size: 22px;
  font-weight: 700;
}

.header-note {
  color: #6b7280;
}
</style>
