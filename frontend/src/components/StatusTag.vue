<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{
  value: string | boolean;
}>();

const type = computed(() => {
  const value = String(props.value);
  if (value === "AVAL" || value === "true") {
    return "success";
  }
  if (value === "LOCKED") {
    return "danger";
  }
  if (value === "HOLD" || value === "false") {
    return "warning";
  }
  return "info";
});
</script>

<template>
  <el-tag :type="type">{{ String(value) }}</el-tag>
</template>
