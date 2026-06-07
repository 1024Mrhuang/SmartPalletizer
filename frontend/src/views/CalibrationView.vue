<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";

import { api } from "@/api/client";
import type { MaterialRow } from "@/types";

const materials = ref<MaterialRow[]>([]);
const selectedMaterial = ref("");
const qty = ref(10);
const loadPercent = ref(50);
const history = ref<{ calibrations: any[]; exceptions: any[] } | null>(null);

async function loadMaterials() {
  materials.value = await api.getMaterials();
  if (!selectedMaterial.value && materials.value.length > 0) {
    selectedMaterial.value = materials.value[0].material_code;
  }
}

async function loadHistory() {
  if (!selectedMaterial.value) {
    return;
  }
  history.value = await api.getMaterialHistory(selectedMaterial.value);
}

async function submitCalibration() {
  await api.createCalibration({
    material_code: selectedMaterial.value,
    qty: qty.value,
    load_percent: loadPercent.value,
  });
  ElMessage.success("容量标定已更新");
  await Promise.all([loadMaterials(), loadHistory()]);
}

watch(selectedMaterial, () => {
  void loadHistory();
});

onMounted(async () => {
  await loadMaterials();
  await loadHistory();
});
</script>

<template>
  <div class="page-shell">
    <h1 class="page-title">容量标定</h1>
    <p class="page-subtitle">录入当前托盘装载率和数量，系统按平滑规则回写物料的 unit_volume。</p>

    <el-card class="content-card" shadow="hover">
      <template #header>人工容量标定</template>
      <el-form label-width="160px" style="max-width: 680px;">
        <el-form-item label="物料">
          <el-select v-model="selectedMaterial" placeholder="请选择物料" style="width: 100%;">
            <el-option
              v-for="item in materials"
              :key="item.material_code"
              :label="`${item.material_code} - ${item.name}`"
              :value="item.material_code"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="物料数量">
          <el-input-number v-model="qty" :min="1" :precision="2" />
        </el-form-item>
        <el-form-item label="当前托盘装载率(%)">
          <el-input-number v-model="loadPercent" :min="1" :max="100" :precision="2" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="large" @click="submitCalibration">提交标定</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card class="content-card" shadow="hover">
      <template #header>物料当前参数</template>
      <el-table :data="materials" border>
        <el-table-column prop="material_code" label="物料编码" min-width="140" />
        <el-table-column prop="name" label="名称" min-width="180" />
        <el-table-column prop="unit_volume" label="单位体积" min-width="120" />
        <el-table-column prop="is_key" label="关键件" min-width="100">
          <template #default="{ row }">{{ row.is_key ? '是' : '否' }}</template>
        </el-table-column>
        <el-table-column prop="learning_count" label="标定次数" min-width="100" />
        <el-table-column prop="latest_calibration_at" label="最近标定" min-width="160">
          <template #default="{ row }">{{ row.latest_calibration_at ?? '未标定' }}</template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card class="content-card" shadow="hover">
      <template #header>标定与异常历史</template>
      <el-tabs>
        <el-tab-pane label="标定日志">
          <el-table :data="history?.calibrations ?? []" border>
            <el-table-column prop="source" label="来源" min-width="110" />
            <el-table-column prop="qty" label="数量" min-width="100" />
            <el-table-column prop="load_percent" label="装载率(%)" min-width="110" />
            <el-table-column prop="old_unit_volume" label="旧值" min-width="120" />
            <el-table-column prop="new_unit_volume" label="新值" min-width="120" />
            <el-table-column prop="created_at" label="时间" min-width="180" />
          </el-table>
        </el-tab-pane>
        <el-tab-pane label="异常反馈">
          <el-table :data="history?.exceptions ?? []" border>
            <el-table-column prop="exception_type" label="异常类型" min-width="140" />
            <el-table-column prop="message" label="说明" min-width="420" />
            <el-table-column prop="adjustment_applied" label="已调整" min-width="120" />
            <el-table-column prop="created_at" label="时间" min-width="180" />
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </el-card>
  </div>
</template>
