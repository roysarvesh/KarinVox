// Locked TypeScript contracts matching crates/core-contracts

export type ExecutionMode = "POINT_ONLY" | "ACT";

export type ActionKind =
  | "highlight"
  | "click"
  | "double_click"
  | "right_click"
  | "type"
  | "scroll"
  | "hotkey"
  | "none";

export type RiskTier = "SAFE_READ" | "LOCAL_MUTATE" | "DESTRUCTIVE_CONFIRM";

export type GroundingSource = "vlm" | "a11y_tree" | "hybrid";

export interface NormalizedBBox {
  x: number; // [0.0, 1.0]
  y: number; // [0.0, 1.0]
  w: number; // [0.0, 1.0]
  h: number; // [0.0, 1.0]
}

export interface NormalizedPoint {
  x: number; // [0.0, 1.0]
  y: number; // [0.0, 1.0]
}

export interface GroundingAction {
  action: ActionKind;
  target_bbox: NormalizedBBox;
  normalized_xy: NormalizedPoint;
  display_id: string;
  confidence: number; // [0.0, 1.0]
  reasoning: string;
  risk_tier: RiskTier;
  grounding_source: GroundingSource;
  requires_confirmation: boolean;
  text_payload: string | null;
}

export interface DisplayInfo {
  id: string;
  origin_x: number;
  origin_y: number;
  physical_width: number;
  physical_height: number;
  scale_factor: number;
  is_primary: boolean;
}

export interface VirtualBounds {
  min_x: number;
  min_y: number;
  max_x: number;
  max_y: number;
}

export interface DisplayTopology {
  displays: DisplayInfo[];
  virtual_bounds: VirtualBounds;
}

export type IpcEventName =
  | "overlay:render_action"
  | "overlay:clear"
  | "killswitch:triggered"
  | "ptt:transcript"
  | "pipeline:status"
  | "audit:entry";

export interface IpcEventEnvelope<T = Record<string, unknown>> {
  event: IpcEventName;
  timestamp_ms: number;
  payload: T;
}

export interface SystemStatus {
  mode: ExecutionMode;
  kill_switch_engaged: boolean;
  air_gap_enforced: boolean;
  privacy_curtain_enabled: boolean;
  local_endpoints: {
    ollama: boolean;
    llama_cpp: boolean;
    whisper_cpp: boolean;
    piper_tts: boolean;
  };
  hardware: {
    ram_gb: number;
    vram_gb: number;
    recommended_tier: "eco-cpu" | "balanced-8gb" | "pro-16gb";
  };
  permissions: {
    screen_capture: boolean;
    accessibility: boolean;
    input_injection: boolean;
    microphone: boolean;
  };
}
