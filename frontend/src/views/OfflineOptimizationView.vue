<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { ElMessage } from "element-plus";

import { api } from "@/api/client";
import StatCard from "@/components/StatCard.vue";
import type { OptimizationResult } from "@/types";

const taskId = ref<string | null>(null);
const taskStatus = ref("EMPTY");
const progress = ref(0);
const message = ref("尚未启动离线优化");
const result = ref<OptimizationResult | null>(null);
let timer: number | undefined;

interface TrayTaskView {
  tray_code: string;
  released: boolean;
  incoming: Array<{ from: string; material: string; qty: number | string; type: string }>;
  outgoing: Array<{ to: string; material: string; qty: number | string; type: string }>;
}

const taskNameMap: Record<string, string> = {
  PUTAWAY: "入库上架",
  TRANSFER: "物料转移",
  ISOLATE_NO_DEMAND: "无需求隔离",
  MERGE: "托盘合并",
};

const trayTasks = computed<TrayTaskView[]>(() => {
  if (!result.value?.tasks?.length) return [];
  const map = new Map<string, TrayTaskView>();

  for (const t of result.value.tasks) {
    const source = t.source_tray_code as string | null;
    const target = t.target_tray_code as string | null;
    const mat = t.material_code as string;
    const qty = t.qty ?? 0;
    const type = taskNameMap[t.task_type as string] || t.task_type;

    if (source) {
      if (!map.has(source)) {
        map.set(source, { tray_code: source, released: !!t.released_tray, incoming: [], outgoing: [] });
      }
      map.get(source)!.outgoing.push({ to: target || "—", material: mat, qty, type });
      if (t.released_tray) map.get(source)!.released = true;
    }
    if (target) {
      if (!map.has(target)) {
        map.set(target, { tray_code: target, released: false, incoming: [], outgoing: [] });
      }
      map.get(target)!.incoming.push({ from: source || "入库", material: mat, qty, type });
    }
  }
  return Array.from(map.values()).sort((a, b) => a.tray_code.localeCompare(b.tray_code));
});

async function poll(task: string) {
  const response = await api.getOfflineOptimization(task);
  taskStatus.value = response.status;
  progress.value = response.progress;
  message.value = response.message;
  result.value = response.result;
  if (response.status === "SUCCEEDED" || response.status === "FAILED") {
    stopPolling();
  }
}

function stopPolling() {
  if (timer) {
    window.clearInterval(timer);
    timer = undefined;
  }
}

async function startOptimization() {
  const response = await api.startOfflineOptimization();
  taskId.value = response.task_id;
  taskStatus.value = response.status;
  progress.value = 0;
  message.value = "后台任务已启动";
  result.value = null;
  stopPolling();
  timer = window.setInterval(() => {
    if (taskId.value) {
      void poll(taskId.value);
    }
  }, 1500);
  ElMessage.success("离线优化任务已启动");
}

async function loadLatest() {
  try {
    const latest = await api.getLatestOptimization();
    taskId.value = latest.task_id;
    taskStatus.value = latest.status;
    result.value = latest.result;
    if (latest.status === "SUCCEEDED") {
      progress.value = 100;
      message.value = "已加载最近一次结果";
    } else if (latest.status === "EMPTY") {
      progress.value = 0;
      message.value = "暂无优化记录";
    } else if (latest.status === "FAILED") {
      progress.value = 100;
      message.value = "最近一次执行失败";
    } else if (latest.status === "RUNNING" || latest.status === "PENDING") {
      progress.value = 0;
      message.value = "有任务正在执行中";
      if (latest.task_id) {
        taskId.value = latest.task_id;
        stopPolling();
        timer = window.setInterval(() => {
          if (taskId.value) void poll(taskId.value);
        }, 1500);
      }
    }
  } catch (_err) {
    ElMessage.error("加载最近结果失败，请检查后端是否正常运行");
  }
}

onMounted(loadLatest);
onUnmounted(stopPolling);
</script>

<template>
  <div class="page-shell">
    <h1 class="page-title">离线全局优化</h1>
    <p class="page-subtitle">齐套物料按订单关联组盘，通用物料合并装箱减少托盘占用。</p>

    <div class="toolbar">
      <el-button type="primary" size="large" @click="startOptimization">启动离线优化</el-button>
      <el-button size="large" @click="loadLatest">加载最近结果</el-button>
    </div>

    <div class="card-grid">
      <StatCard title="任务状态" :value="taskStatus" :hint="message" />
      <StatCard title="任务编号" :value="taskId ?? '暂无'" />
      <StatCard title="进度" :value="`${progress}%`" />
      <StatCard
        title="生成新托盘"
        :value="result?.summary?.new_tray_count ?? 0"
        hint="齐套物料 + 通用物料组盘"
      />
    </div>

    <el-card class="content-card" shadow="hover">
      <template #header>执行进度</template>
      <el-progress :percentage="progress" :status="taskStatus === 'FAILED' ? 'exception' : undefined" />
      <p class="muted-text" style="margin-top: 12px;">{{ message }}</p>
    </el-card>

    <el-card v-if="result?.summary" class="content-card" shadow="hover">
      <template #header>组盘汇总</template>
      <el-descriptions :column="3" border>
        <el-descriptions-item label="入库单数">{{ result.summary.inbound_count }}</el-descriptions-item>
        <el-descriptions-item label="生成新托盘">{{ result.summary.new_tray_count }}</el-descriptions-item>
        <el-descriptions-item label="涉及物料种类">{{ result.summary.material_type_count }}</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card v-if="result?.order_comparisons?.length" class="content-card" shadow="hover">
      <template #header>订单覆盖情况</template>
      <el-table :data="result.order_comparisons" border>
        <el-table-column prop="order_code" label="订单号" min-width="120" />
        <el-table-column prop="existing_tray_count" label="已有托盘" min-width="90" />
        <el-table-column prop="new_tray_count" label="新增托盘" min-width="90" />
        <el-table-column prop="total_tray_count" label="合计托盘" min-width="90" />
      </el-table>
    </el-card>

    <el-card v-if="trayTasks.length" class="content-card" shadow="hover">
      <template #header>
        <span>托盘任务清单（共 {{ trayTasks.length }} 个托盘）</span>
      </template>

      <div v-for="tray in trayTasks" :key="tray.tray_code" class="tray-task-item">
        <div class="tray-task-header">
          <strong>{{ tray.tray_code }}</strong>
          <el-tag v-if="tray.released" type="success" size="small">已释放</el-tag>
          <el-tag v-else type="info" size="small">操作中</el-tag>
        </div>

        <div v-if="tray.outgoing.length" class="tray-task-group">
          <div class="tray-task-label label-out">移出物料：</div>
          <div v-for="(item, idx) in tray.outgoing" :key="'out-'+idx" class="tray-task-line">
            <span class="task-tag">{{ item.type }}</span>
            物料 <code>{{ item.material }}</code> × {{ item.qty }}
            <span v-if="item.to !== '—'"> → 移至 <strong>{{ item.to }}</strong></span>
          </div>
        </div>

        <div v-if="tray.incoming.length" class="tray-task-group">
          <div class="tray-task-label label-in">移入物料：</div>
          <div v-for="(item, idx) in tray.incoming" :key="'in-'+idx" class="tray-task-line">
            <span class="task-tag">{{ item.type }}</span>
            物料 <code>{{ item.material }}</code> × {{ item.qty }}
            <span v-if="item.from !== '入库'"> ← 来自 <strong>{{ item.from }}</strong></span>
            <span v-else> ← 来自 <strong>入库</strong></span>
          </div>
        </div>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.tray-task-item {
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 14px 18px;
  margin-bottom: 14px;
  background: #f9fafb;
}
.tray-task-header {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  font-size: 15px;
}
.tray-task-group {
  margin-bottom: 6px;
}
.tray-task-label {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 4px;
}
.label-out {
  color: #ef4444;
}
.label-in {
  color: #10b981;
}
.tray-task-line {
  font-size: 13px;
  color: #374151;
  padding: 3px 0 3px 16px;
  border-left: 2px solid #d1d5db;
  margin-bottom: 2px;
}
.task-tag {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 3px;
  font-size: 11px;
  background: #e5e7eb;
  color: #6b7280;
  margin-right: 6px;
}
code {
  background: #e5e7eb;
  padding: 1px 5px;
  border-radius: 3px;
  font-size: 12px;
}
</style>
