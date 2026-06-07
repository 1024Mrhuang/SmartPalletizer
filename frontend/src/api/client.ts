import axios from "axios";

import type { MaterialRow, MergeSuggestion, OptimizationResult, TrayRow } from "@/types";

const client = axios.create({
  baseURL: "/api",
});

export const api = {
  async downloadTemplate() {
    const response = await client.get("/import/template", { responseType: "blob" });
    return response.data as Blob;
  },
  async importExcel(file: File) {
    const formData = new FormData();
    formData.append("file", file);
    const response = await client.post("/import/excel", formData);
    return response.data;
  },
  async getOverview() {
    const response = await client.get("/overview");
    return response.data;
  },
  async getTrays() {
    const response = await client.get<TrayRow[]>("/trays");
    return response.data;
  },
  async lockTray(id: number) {
    const response = await client.post(`/trays/${id}/lock`);
    return response.data;
  },
  async unlockTray(id: number) {
    const response = await client.post(`/trays/${id}/unlock`);
    return response.data;
  },
  async startOfflineOptimization() {
    const response = await client.post("/offline-optimizations/run");
    return response.data as { task_id: string; status: string };
  },
  async getOfflineOptimization(taskId: string) {
    const response = await client.get(`/offline-optimizations/${taskId}`);
    return response.data as {
      task_id: string;
      status: string;
      progress: number;
      message: string;
      result: OptimizationResult | null;
      error: string | null;
    };
  },
  async getLatestOptimization() {
    const response = await client.get("/offline-optimizations/latest");
    return response.data as { task_id: string | null; status: string; result: OptimizationResult | null };
  },
  async getMergeSuggestions(mode = "kit", limit = 5) {
    const response = await client.get<MergeSuggestion[]>("/online-merges/suggestions", { params: { mode, limit } });
    return response.data;
  },
  async executeMerges(suggestions: Array<{ source_tray_code: string; target_tray_code: string }>) {
    const response = await client.post("/online-merges/execute", { suggestions });
    return response.data;
  },
  async getMaterials() {
    const response = await client.get<MaterialRow[]>("/materials");
    return response.data;
  },
  async getMaterialHistory(materialCode: string) {
    const response = await client.get(`/materials/${materialCode}/history`);
    return response.data;
  },
  async createCalibration(payload: { material_code: string; qty: number; load_percent: number }) {
    const response = await client.post("/calibrations", payload);
    return response.data;
  },
};

export default client;
