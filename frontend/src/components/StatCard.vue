<script setup lang="ts">
defineProps<{
  title: string;
  value: string | number;
  hint?: string;
}>();
</script>

<template>
  <el-card shadow="hover">
    <div class="stat-title">{{ title }}</div>
    <div class="stat-value">{{ value }}</div>
    <div class="stat-hint">{{ hint ?? "\u00A0" }}</div>
  </el-card>
</template>

<style scoped>
.stat-title {
  color: #6b7280;
  margin-bottom: 10px;
}

.stat-value {
  font-size: 32px;
  font-weight: 700;
  margin-bottom: 8px;
}

.stat-hint {
  color: #94a3b8;
  min-height: 20px;
}
</style>
