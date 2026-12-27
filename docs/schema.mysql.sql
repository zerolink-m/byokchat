-- MySQL 8.4 reference schema. Apply it in production with alembic upgrade head.
-- Timestamps are Unix seconds in UTC, assigned by the application except for seed rows.

CREATE TABLE users (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	email VARCHAR(254) COLLATE utf8mb4_0900_as_ci NOT NULL,
	password VARCHAR(255) NOT NULL COMMENT 'Argon2id hash',
	`role` ENUM('admin','user') NOT NULL DEFAULT 'user',
	nsfw_mode BOOL NOT NULL DEFAULT false,
	prompt TEXT,
	prompt_rules_default BOOL NOT NULL DEFAULT true,
	prompt_rule_overrides JSON NOT NULL DEFAULT ('{}'),
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_users PRIMARY KEY (id),
	CONSTRAINT uq_users_email UNIQUE (email)
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE TABLE prompt_templates (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	user_id BIGINT UNSIGNED NOT NULL,
	name VARCHAR(128) NOT NULL,
	text TEXT NOT NULL,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_prompt_templates PRIMARY KEY (id),
	CONSTRAINT fk_prompt_templates_user_id_users FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_prompt_templates_user ON prompt_templates (user_id, id);

CREATE TABLE bots (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	user_id BIGINT UNSIGNED NOT NULL,
	name VARCHAR(128) NOT NULL,
	description TEXT NOT NULL,
	system_prompt TEXT,
	greeting TEXT NOT NULL,
	avatar_url VARCHAR(2048),
	visibility ENUM('private','public') NOT NULL DEFAULT 'private',
	generation_settings JSON,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_bots PRIMARY KEY (id),
	CONSTRAINT fk_bots_user_id_users FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_bots_user ON bots (user_id, id);

CREATE INDEX ix_bots_visibility ON bots (visibility, id);

CREATE TABLE providers (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	user_id BIGINT UNSIGNED NOT NULL,
	base_url VARCHAR(255) NOT NULL,
	api_type ENUM('openai_compatible_api') NOT NULL DEFAULT 'openai_compatible_api',
	auth_key VARCHAR(512),
	response_type ENUM('chat_completions','responses','completions') NOT NULL DEFAULT 'chat_completions',
	models JSON NOT NULL,
	models_synced_at BIGINT UNSIGNED,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_providers PRIMARY KEY (id),
	CONSTRAINT ck_providers_models_object CHECK (UPPER(JSON_TYPE(models)) = 'OBJECT'),
	CONSTRAINT fk_providers_user_id_users FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_providers_user ON providers (user_id, id);

CREATE TABLE sessions (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	user_id BIGINT UNSIGNED NOT NULL,
	last_login BIGINT UNSIGNED NOT NULL COMMENT 'Initial login or last successful refresh',
	ip VARBINARY(16),
	user_agent VARCHAR(512),
	time_zone VARCHAR(64),
	language VARCHAR(64),
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_sessions PRIMARY KEY (id),
	CONSTRAINT fk_sessions_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_sessions_expiry ON sessions (last_login, id);

CREATE INDEX ix_sessions_user ON sessions (user_id, id);

CREATE TABLE conversations (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	user_id BIGINT UNSIGNED NOT NULL,
	nsfw_mode BOOL NOT NULL DEFAULT false,
	bot_id BIGINT UNSIGNED,
	origin_bot_id BIGINT UNSIGNED,
	system_prompt TEXT,
	memory TEXT NOT NULL,
	memory_through_id BIGINT UNSIGNED,
	generation_settings_snapshot JSON,
	model VARCHAR(64) COLLATE utf8mb4_0900_bin,
	provider_id BIGINT UNSIGNED,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	analysis_source_revision BIGINT UNSIGNED NOT NULL DEFAULT '1',
	analysis_analyzed_revision BIGINT UNSIGNED,
	analysis_config_version BIGINT UNSIGNED,
	analysis_status VARCHAR(16) NOT NULL DEFAULT 'pending',
	analysis_completed_at BIGINT UNSIGNED,
	analysis_last_message_id BIGINT UNSIGNED,
	analysis_result JSON,
	real_nsfw BOOL NOT NULL DEFAULT false,
	analysis_attempts INTEGER UNSIGNED NOT NULL DEFAULT '0',
	analysis_error VARCHAR(64),
	analysis_next_attempt_at BIGINT UNSIGNED,
	analysis_lease_until BIGINT UNSIGNED,
	analysis_run_id BIGINT UNSIGNED,
	CONSTRAINT pk_conversations PRIMARY KEY (id),
	CONSTRAINT fk_conversations_user_id_users FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
	CONSTRAINT fk_conversations_bot_id_bots FOREIGN KEY(bot_id) REFERENCES bots (id) ON DELETE SET NULL,
	CONSTRAINT fk_conversations_provider_id_providers FOREIGN KEY(provider_id) REFERENCES providers (id) ON DELETE SET NULL
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_conversations_user ON conversations (user_id, id);

CREATE INDEX ix_conversations_origin_bot ON conversations (origin_bot_id, id);

CREATE INDEX ix_conversations_analysis_queue ON conversations (analysis_status, analysis_next_attempt_at, id);

CREATE INDEX ix_conversations_analysis_lease ON conversations (analysis_status, analysis_lease_until, id);

CREATE INDEX ix_conversations_analysis_version ON conversations (analysis_config_version, id);

CREATE TABLE messages (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	conversation_id BIGINT UNSIGNED NOT NULL,
	reply_to_id BIGINT UNSIGNED,
	variant_group_id BIGINT UNSIGNED,
	`role` ENUM('user','assistant') NOT NULL,
	kind ENUM('text','greeting','generation_error') NOT NULL DEFAULT 'text',
	content MEDIUMTEXT NOT NULL,
	error_code VARCHAR(3),
	is_current BOOL NOT NULL DEFAULT true,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_messages PRIMARY KEY (id),
	CONSTRAINT fk_messages_conversation_id_conversations FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
	CONSTRAINT fk_messages_reply_to_id_messages FOREIGN KEY(reply_to_id) REFERENCES messages (id) ON DELETE SET NULL
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_messages_context ON messages (conversation_id, is_current, id);

CREATE INDEX ix_messages_history ON messages (conversation_id, id);

CREATE INDEX ix_messages_variant_group ON messages (conversation_id, variant_group_id);

CREATE INDEX ix_messages_kind ON messages (conversation_id, kind, id);

CREATE TABLE generation_requests (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	conversation_id BIGINT UNSIGNED NOT NULL,
	idempotency_key VARBINARY(128) NOT NULL,
	request_hash BINARY(32) NOT NULL,
	state VARCHAR(16) NOT NULL,
	active_slot SMALLINT GENERATED ALWAYS AS (CASE WHEN state = 'running' THEN 1 ELSE NULL END) STORED,
	operation VARCHAR(16) NOT NULL DEFAULT 'generation',
	response_snapshot JSON,
	failure_code VARCHAR(3),
	user_message_id BIGINT UNSIGNED,
	response_message_id BIGINT UNSIGNED,
	removed_error_id BIGINT UNSIGNED,
	lease_until BIGINT UNSIGNED,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_generation_requests PRIMARY KEY (id),
	CONSTRAINT uq_generation_request UNIQUE (conversation_id, idempotency_key),
	CONSTRAINT uq_generation_active UNIQUE (conversation_id, active_slot),
	CONSTRAINT fk_generation_requests_conversation_id_conversations FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
	CONSTRAINT fk_generation_requests_user_message_id_messages FOREIGN KEY(user_message_id) REFERENCES messages (id) ON DELETE SET NULL,
	CONSTRAINT fk_generation_requests_response_message_id_messages FOREIGN KEY(response_message_id) REFERENCES messages (id) ON DELETE SET NULL
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_generation_lease ON generation_requests (state, lease_until);

CREATE TABLE service_settings (
	id TINYINT UNSIGNED NOT NULL DEFAULT '1',
	generation_defaults JSON NOT NULL,
	fallback_limits JSON NOT NULL,
	analysis_enabled BOOL NOT NULL DEFAULT false,
	analysis_provider_id BIGINT UNSIGNED,
	analysis_model VARCHAR(64) COLLATE utf8mb4_0900_bin,
	analysis_config_version BIGINT UNSIGNED NOT NULL DEFAULT '1',
	analysis_prompt_version INTEGER UNSIGNED NOT NULL DEFAULT '1',
	analysis_schema_version INTEGER UNSIGNED NOT NULL DEFAULT '2',
	analysis_output_tokens INTEGER UNSIGNED NOT NULL DEFAULT '1024',
	analysis_interval_seconds INTEGER UNSIGNED NOT NULL DEFAULT '60',
	analysis_batch_size INTEGER UNSIGNED NOT NULL DEFAULT '10',
	analysis_max_attempts INTEGER UNSIGNED NOT NULL DEFAULT '3',
	analysis_lease_seconds INTEGER UNSIGNED NOT NULL DEFAULT '300',
	analysis_explanations_enabled BOOL NOT NULL DEFAULT false,
	analysis_explanation_output_tokens INTEGER UNSIGNED NOT NULL DEFAULT '4096',
	analysis_description_max_chars INTEGER UNSIGNED NOT NULL DEFAULT '350',
	analysis_max_citations INTEGER UNSIGNED NOT NULL DEFAULT '2',
	analysis_quote_max_chars INTEGER UNSIGNED NOT NULL DEFAULT '200',
	analysis_explanation_language VARCHAR(16) NOT NULL DEFAULT 'ru',
	explanation_config_version BIGINT UNSIGNED NOT NULL DEFAULT '1',
	real_nsfw_rules JSON NOT NULL,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_service_settings PRIMARY KEY (id),
	CONSTRAINT ck_service_settings_singleton CHECK (id = 1),
	CONSTRAINT fk_service_settings_analysis_provider_id_providers FOREIGN KEY(analysis_provider_id) REFERENCES providers (id) ON DELETE SET NULL
)ENGINE=InnoDB CHARSET=utf8mb4;

INSERT INTO service_settings
	(id, generation_defaults, fallback_limits, analysis_enabled,
	 analysis_config_version, analysis_prompt_version, analysis_schema_version,
	 analysis_output_tokens, analysis_interval_seconds, analysis_batch_size,
	 analysis_max_attempts, analysis_lease_seconds, real_nsfw_rules,
	 added_at, updated_at)
VALUES
	(1, JSON_OBJECT(), JSON_OBJECT(), false, 1, 1, 2, 1024, 60, 10, 3, 300,
	 JSON_OBJECT('adult_content', 70, 'explicit_sexual_content', 50),
	 UNIX_TIMESTAMP(), UNIX_TIMESTAMP());

CREATE TABLE usage_events (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	created_at BIGINT UNSIGNED NOT NULL,
	event_type VARCHAR(48) NOT NULL,
	user_id BIGINT UNSIGNED,
	bot_id BIGINT UNSIGNED,
	conversation_id BIGINT UNSIGNED,
	message_id BIGINT UNSIGNED,
	amount BIGINT UNSIGNED NOT NULL DEFAULT '1',
	event_key VARBINARY(160) NOT NULL,
	metadata JSON,
	CONSTRAINT pk_usage_events PRIMARY KEY (id),
	CONSTRAINT ck_usage_events_positive_amount CHECK (amount > 0),
	CONSTRAINT uq_usage_events_event_key UNIQUE (event_key)
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_usage_events_type_time ON usage_events (event_type, created_at);

CREATE INDEX ix_usage_events_bot_time_type ON usage_events (bot_id, created_at, event_type);

CREATE INDEX ix_usage_events_time_id ON usage_events (created_at, id);

INSERT INTO usage_events (event_type, created_at, event_key)
VALUES ('collection_started', UNIX_TIMESTAMP(), 'collection_started');

CREATE TABLE analysis_runs (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	conversation_id BIGINT UNSIGNED NOT NULL,
	source_revision BIGINT UNSIGNED NOT NULL,
	config_version BIGINT UNSIGNED NOT NULL,
	last_message_id BIGINT UNSIGNED,
	provider_id BIGINT UNSIGNED NOT NULL,
	model VARCHAR(64) COLLATE utf8mb4_0900_bin NOT NULL,
	prompt_version INTEGER UNSIGNED NOT NULL,
	schema_version INTEGER UNSIGNED NOT NULL,
	budget JSON NOT NULL,
	state VARCHAR(16) NOT NULL DEFAULT 'running',
	active_slot SMALLINT GENERATED ALWAYS AS (CASE WHEN state IN ('running', 'retry_wait') THEN 1 ELSE NULL END) STORED,
	lease_token BINARY(16),
	source_tokens BIGINT UNSIGNED,
	parts_count INTEGER UNSIGNED,
	error_code VARCHAR(64),
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	finished_at BIGINT UNSIGNED,
	CONSTRAINT pk_analysis_runs PRIMARY KEY (id),
	CONSTRAINT fk_analysis_runs_conversation_id_conversations FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
	CONSTRAINT uq_analysis_active UNIQUE (conversation_id, active_slot)
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_analysis_revision ON analysis_runs (conversation_id, source_revision, config_version);

CREATE TABLE analysis_explanations (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	conversation_id BIGINT UNSIGNED NOT NULL,
	run_id BIGINT UNSIGNED NOT NULL,
	source_revision BIGINT UNSIGNED NOT NULL,
	config_version BIGINT UNSIGNED NOT NULL,
	explanation_config_version BIGINT UNSIGNED NOT NULL DEFAULT '1',
	schema_version INTEGER UNSIGNED NOT NULL DEFAULT '1',
	status VARCHAR(16) NOT NULL DEFAULT 'pending',
	result JSON,
	checkpoint JSON,
	attempts INTEGER UNSIGNED NOT NULL DEFAULT '0',
	error_code VARCHAR(64),
	next_attempt_at BIGINT UNSIGNED,
	lease_until BIGINT UNSIGNED,
	lease_token BINARY(16),
	completed_at BIGINT UNSIGNED,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_analysis_explanations PRIMARY KEY (id),
	CONSTRAINT uq_analysis_explanations_conversation_id UNIQUE (conversation_id),
	CONSTRAINT fk_analysis_explanations_conversation_id_conversations FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
	CONSTRAINT fk_analysis_explanations_run_id_analysis_runs FOREIGN KEY(run_id) REFERENCES analysis_runs (id) ON DELETE CASCADE
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_analysis_explanations_queue ON analysis_explanations (status, next_attempt_at, id);

CREATE INDEX ix_analysis_explanations_lease ON analysis_explanations (status, lease_until, id);

CREATE TABLE analysis_parts (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
	run_id BIGINT UNSIGNED NOT NULL,
	level INTEGER UNSIGNED NOT NULL DEFAULT '0',
	part_number INTEGER UNSIGNED NOT NULL,
	source_token_start BIGINT UNSIGNED NOT NULL,
	source_token_end BIGINT UNSIGNED NOT NULL,
	primary_token_count BIGINT UNSIGNED GENERATED ALWAYS AS (source_token_end - source_token_start) STORED NOT NULL,
	state VARCHAR(16) NOT NULL DEFAULT 'pending',
	attempts INTEGER UNSIGNED NOT NULL DEFAULT '0',
	result JSON,
	error_code VARCHAR(64),
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_analysis_parts PRIMARY KEY (id),
	CONSTRAINT fk_analysis_parts_run_id_analysis_runs FOREIGN KEY(run_id) REFERENCES analysis_runs (id) ON DELETE CASCADE,
	CONSTRAINT uq_analysis_part UNIQUE (run_id, level, part_number),
	CONSTRAINT ck_analysis_parts_range CHECK (source_token_end > source_token_start)
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_analysis_parts_state ON analysis_parts (run_id, state, level, part_number);
