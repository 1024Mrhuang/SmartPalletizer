<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";

import { api } from "@/api/client";
import StatCard from "@/components/StatCard.vue";
import StatusTag from "@/components/StatusTag.vue";
import type { OverviewSummary, TrayRow } from "@/types";

const summary = ref<OverviewSummary>({
  materials: 0,
  orders: 0,
  trays: 0,
  empty_trays: 0,
  locked_trays: 0,
  key_materials: 0,
  general_materials: 0,
});
const trays = ref<TrayRow[]>([]);
const loading = ref(false);

async function loadData() {
  loading.value = true;
  try {
    const [overview, trayRows] = await Promise.all([api.getOverview(), api.getTrays()]);
    summary.value = overview.summary;
    trays.value = trayRows;
  } finally {
    loading.value = false;
  }
}

async function toggleLock(row: TrayRow) {
  if (row.manual_locked || row.biz_status === "LOCKED") {
    await api.unlockTray(row.id);
    ElMessage.success(`已解锁 ${row.tray_code}`);
  } else {
    await api.lockTray(row.id);
    ElMessage.success(`已锁定 ${row.tray_code}`);
  }
  await loadData();
}

onMounted(loadData);
</script>

<template>
  <div class="page-shell">
    <h1 class="page-title">数据总览</h1>
    <p class="page-subtitle">查看主数据规模、托盘状态和最近一次优化摘要。</p>

    <div class="card-grid">
      <StatCard title="物料总数" :value="summary.materials" />
      <StatCard title="关键物料" :value="summary.key_materials ?? '-'" hint="项目齐套物料" />
      <StatCard title="通用物料" :value="summary.general_materials ?? '-'" hint="备件辅料" />
      <StatCard title="订单总数" :value="summary.orders" />
      <StatCard title="托盘总数" :value="summary.trays" />
      <StatCard title="空托盘数" :value="summary.empty_trays" />
      <StatCard title="锁定托盘数" :value="summary.locked_trays" />
    </div>

    <el-card class="content-card" shadow="hover">
      <template #header>
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <span>托盘状态管理</span>
          <el-button type="primary" @click="loadData" :loading="loading">刷新</el-button>
        </div>
      </template>
      <el-table :data="trays" border v-loading="loading">
        <el-table-column prop="tray_code" label="托盘编码" min-width="130" />
        <el-table-column label="位置状态" min-width="110">
          <template #default="{ row }">
            <StatusTag :value="row.location_status" />
          </template>
        </el-table-column>
        <el-table-column label="业务状态" min-width="110">
          <template #default="{ row }">
            <StatusTag :value="row.biz_status" />
          </template>
        </el-table-column>
        <el-table-column label="人工锁定" min-width="100">
          <template #default="{ row }">
            <StatusTag :value="row.manual_locked" />
          </template>
        </el-table-column>
        <el-table-column prop="load_percent" label="装载率(%)" min-width="110" />
        <el-table-column label="库存明细" min-width="420">
          <template #default="{ row }">
            <span v-if="row.inventories.length === 0" class="muted-text">空托盘</span>
            <template v-for="item in row.inventories" :key="`${row.tray_code}-${item.material_code}`">
              <el-tag
                :type="item.is_key ? 'success' : 'info'"
                style="margin-right: 6px; margin-bottom: 6px;" size="small"
              >
                {{ item.is_key ? '关键' : '通用' }} {{ item.material_code }} / {{ item.qty }}
              </el-tag>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="操作" min-width="120" fixed="right">
          <template #default="{ row }">
            <el-button
              :type="row.manual_locked || row.biz_status === 'LOCKED' ? 'success' : 'danger'"
              @click="toggleLock(row)"
            >
              {{ row.manual_locked || row.biz_status === "LOCKED" ? "解锁" : "锁定" }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>
