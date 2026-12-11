-- bfl-migration: rerunnable
-- 超级因子方案：平台第二类方案的登记与预测表（合同见 docs/architecture/SUPER_FACTOR_LAB.md）。
-- 布局对齐 t_scheme_registry / t_scheme_predictions，Dashboard 查询层可按表组复用；Actual 与标的表共用。
-- 预测由 scheduler.super_factor_runner 按批写入，只经 scheduler.repository，业务键永久 insert-only；无 run_id。
-- result_segment 与 migration 027 / FACTOR_LAB_LIVE_FEATURE_START_DATE 同用 2026-06-01 边界。

CREATE TABLE IF NOT EXISTS t_super_factor_registry (
  id int NOT NULL AUTO_INCREMENT,
  scheme_id varchar(64) NOT NULL,
  base_scheme_id varchar(64) NOT NULL,
  name varchar(128) NOT NULL,
  owner varchar(64) NOT NULL,
  description text,
  horizon int NOT NULL,
  task_type varchar(32) NOT NULL,
  runtime_type varchar(32) NOT NULL DEFAULT 'super_factor_frozen',
  frequency varchar(32) NOT NULL,
  target_tenor varchar(16) NOT NULL,
  status enum('active','paused','archived') NOT NULL DEFAULT 'active',
  deployed_at date DEFAULT NULL,
  research_round varchar(16) DEFAULT NULL,
  extra json DEFAULT NULL,
  created_at datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_super_factor_registry_scheme (scheme_id),
  KEY idx_super_factor_registry_base (base_scheme_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS t_super_factor_predictions (
  id bigint NOT NULL AUTO_INCREMENT,
  scheme_id varchar(64) NOT NULL,
  target_tenor varchar(64) NOT NULL,
  horizon int NOT NULL,
  predict_date date NOT NULL,
  target_date date NOT NULL,
  feature_date date NOT NULL,
  result_segment enum('backtest','live') GENERATED ALWAYS AS (CASE WHEN feature_date < '2026-06-01' THEN 'backtest' ELSE 'live' END) VIRTUAL,
  predicted_direction tinyint NOT NULL COMMENT '1=涨, -1=跌, 0=不出手',
  backtest_actual_direction tinyint DEFAULT NULL,
  model_version varchar(64) DEFAULT NULL,
  extra json DEFAULT NULL,
  created_at datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_super_factor_prediction (scheme_id, target_tenor, horizon, target_date),
  KEY idx_super_factor_feature_date (scheme_id, feature_date),
  KEY idx_super_factor_target_date (target_tenor, target_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
