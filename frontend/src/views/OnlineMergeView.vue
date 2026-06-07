<script setup lang="ts">
import { ref } from "vue";
import { ElMessage } from "element-plus";

import { api } from "@/api/client";
import type { MergeSuggestion } from "@/types";

const mode = ref<"kit" | "general">("kit");
const limit = ref(5);
const loading = ref(false);
const suggestions = ref<MergeSuggestion[]>([]);
const selectedRows = ref<MergeSuggestion[]>([]);

const modeLabel = {
  kit: "齐套合并",
  general: "通用合并",
};

function onSelectionChange(rows: MergeSuggestion[]) {
  selectedRows.value = rows;
}

async function loadSuggestions() {
  loading.value = true;
  try {
    suggestions.value = await api.getMergeSuggestions(mode.value, limit.value);
    ElMessage.success(`已获取 ${suggestions.value.length} 条${modeLabel[mode.value]}建议`);
  } finally {
    loading.value = false;
  }
}

async function executeSelected() {
  if (selectedRows.value.length === 0) {
    ElMessage.warning("请先勾选建议");
    return;
  }
  const response = await api.executeMerges(
    selectedRows.value.map((item) => ({
      source_tray_code: item.source_tray_code,
      target_tray_code: item.target_tray_code,
    })),
  );
  ElMessage.success(`已执行 ${response.applied_count} 条建议`);
  await loadSuggestions();
}
</script>

<template>
  <div class="page-shell">
    <h1 class="page-title">托盘在线合并</h1>
    <p class="page-subtitle">齐套合并：同一订单的物料合并到更少托盘；通用合并：非订单物料按类合并，释放空托盘。</p>

    <div class="toolbar">
      <el-radio-group v-model="mode" size="large" @change="() => { suggestions = []; selectedRows = []; }">
        <el-radio-button value="kit">齐套合并</el-radio-button>
        <el-radio-button value="general">通用合并</el-radio-button>
      </el-radio-group>
      <el-select v-model="limit" style="width: 90px">
        <el-option :value="5" label="5条" />
        <el-option :value="15" label="15条" />
        <el-option :value="30" label="30条" />
        <el-option :value="50" label="50条" />
      </el-select>
      <el-button type="primary" size="large" :loading="loading" @click="loadSuggestions">获取建议</el-button>
      <el-button type="success" size="large" @click="executeSelected">执行勾选</el-button>
    </div>

    <el-card v-if="suggestions.length" class="content-card" shadow="hover">
      <template #header>{{ modeLabel[mode] }}建议 · 共 {{ suggestions.length }} 条</template>
      <el-table :data="suggestions" border v-loading="loading" @selection-change="onSelectionChange">
        <el-table-column type="selection" width="48" />
        <el-table-column prop="source_tray_code" label="源托盘" min-width="130" />
        <el-table-column prop="target_tray_code" label="目标托盘" min-width="130" />
        <el-table-column prop="released_trays" label="释放空盘" min-width="90" />
        <el-table-column prop="target_load_percent" label="合并后装载率" min-width="120">
          <template #default="{ row }">{{ row.target_load_percent }}%</template>
        </el-table-column>
        <el-table-column label="移动物料" min-width="300">
          <template #default="{ row }">
            <el-tag
              v-for="item in row.materials"
              :key="`${row.source_tray_code}-${item.material_code}`"
              style="margin-right: 6px; margin-bottom: 4px;" size="small"
            >
              {{ item.material_code }} x{{ item.qty }}
            </el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-empty v-else description="请选择合并模式后点击获取建议" />
  </div>
</template>
