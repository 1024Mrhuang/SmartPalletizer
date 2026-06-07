<script setup lang="ts">
import { ref } from "vue";
import { ElMessage } from "element-plus";

import { api } from "@/api/client";

const uploading = ref(false);
const importResult = ref<Record<string, number> | null>(null);
const errors = ref<string[]>([]);

function saveBlob(blob: Blob, filename: string) {
  const url = window.URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  window.URL.revokeObjectURL(url);
}

async function downloadTemplate() {
  const blob = await api.downloadTemplate();
  saveBlob(blob, "smartpalletizer-template.xlsx");
}

async function handleUpload(uploadFile: { raw?: File }) {
  if (!uploadFile.raw) {
    return;
  }
  uploading.value = true;
  importResult.value = null;
  errors.value = [];
  try {
    const response = await api.importExcel(uploadFile.raw);
    if (response.success) {
      importResult.value = response.summary;
      ElMessage.success("Excel 导入成功");
    } else {
      errors.value = response.errors ?? ["导入失败"];
      ElMessage.error("校验未通过");
    }
  } finally {
    uploading.value = false;
  }
}
</script>

<template>
  <div class="page-shell">
    <h1 class="page-title">Excel 导入页</h1>
    <p class="page-subtitle">下载模板、填写四个 sheet、上传后严格校验并导入 SQLite。</p>

    <div class="toolbar">
      <el-button type="primary" size="large" @click="downloadTemplate">下载模板</el-button>
      <el-upload :show-file-list="false" :auto-upload="false" :on-change="handleUpload" accept=".xlsx">
        <el-button type="success" size="large" :loading="uploading">上传 Excel</el-button>
      </el-upload>
    </div>

    <el-card class="content-card" shadow="hover">
      <template #header>模板说明</template>
      <el-alert
        title="必须包含 Materials、Orders、CurrentInventory、Inbounds 四个 sheet，列名需与模板完全一致。"
        type="info"
        :closable="false"
      />
    </el-card>

    <el-card v-if="importResult" class="content-card" shadow="hover">
      <template #header>导入结果</template>
      <el-descriptions :column="3" border>
        <el-descriptions-item label="物料">{{ importResult.materials }}</el-descriptions-item>
        <el-descriptions-item label="订单">{{ importResult.orders }}</el-descriptions-item>
        <el-descriptions-item label="订单行">{{ importResult.order_lines }}</el-descriptions-item>
        <el-descriptions-item label="托盘">{{ importResult.trays }}</el-descriptions-item>
        <el-descriptions-item label="库存行">{{ importResult.tray_inventories }}</el-descriptions-item>
        <el-descriptions-item label="到货">{{ importResult.inbounds }}</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card v-if="errors.length" class="content-card" shadow="hover">
      <template #header>校验错误</template>
      <el-table :data="errors.map((error) => ({ error }))" border>
        <el-table-column prop="error" label="错误说明" min-width="900" />
      </el-table>
    </el-card>
  </div>
</template>
