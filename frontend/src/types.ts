export interface OverviewSummary {
  materials: number;
  key_materials?: number;
  general_materials?: number;
  orders: number;
  trays: number;
  empty_trays: number;
  locked_trays: number;
}

export interface TrayInventoryRow {
  material_code: string;
  material_name: string;
  qty: number;
  is_key?: boolean;
}

export interface TrayRow {
  id: number;
  tray_code: string;
  location_status: string;
  biz_status: string;
  manual_locked: boolean;
  load_percent: number;
  inventories: TrayInventoryRow[];
}

export interface OrderComparison {
  order_code: string;
  existing_tray_count: number;
  new_tray_count: number;
  total_tray_count: number;
}

export interface GeneratedTask {
  task_type: string;
  source_tray_code: string | null;
  target_tray_code: string | null;
  material_code: string | null;
  qty: number | null;
  detail: string;
  released_tray?: boolean;
}

export interface OptimizationResult {
  task_id: string;
  status: string;
  order_comparisons: OrderComparison[];
  tasks: GeneratedTask[];
  summary: {
    inbound_count: number;
    new_tray_count: number;
    demand_tray_count?: number;
    general_tray_count?: number;
    material_type_count: number;
    generated_task_count: number;
  };
}

export interface MergeSuggestion {
  source_tray_code: string;
  target_tray_code: string;
  released_trays: number;
  target_load_percent: number;
  materials: Array<{ material_code: string; qty: number }>;
}

export interface MaterialRow {
  material_code: string;
  name: string;
  unit_volume: number;
  is_key: boolean;
  learning_count: number;
  latest_calibration_at: string | null;
}
