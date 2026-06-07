import { createRouter, createWebHistory } from "vue-router";

const routes = [
  { path: "/", redirect: "/import" },
  { path: "/import", name: "import", component: () => import("@/views/ImportView.vue") },
  { path: "/overview", name: "overview", component: () => import("@/views/OverviewView.vue") },
  {
    path: "/offline-optimization",
    name: "offline-optimization",
    component: () => import("@/views/OfflineOptimizationView.vue"),
  },
  { path: "/online-merge", name: "online-merge", component: () => import("@/views/OnlineMergeView.vue") },
  { path: "/calibration", name: "calibration", component: () => import("@/views/CalibrationView.vue") },
];

const router = createRouter({
  history: createWebHistory(),
  routes,
});

export default router;
