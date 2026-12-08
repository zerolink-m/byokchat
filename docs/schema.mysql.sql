-- MySQL 8.4 reference schema. Apply it in production with alembic upgrade head.
-- Timestamps are Unix seconds in UTC and assigned by the application.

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
	system_prompt TEXT,
	memory TEXT NOT NULL,
	memory_through_id BIGINT UNSIGNED,
	generation_settings_snapshot JSON,
	model VARCHAR(64) COLLATE utf8mb4_0900_bin,
	provider_id BIGINT UNSIGNED,
	added_at BIGINT UNSIGNED NOT NULL,
	updated_at BIGINT UNSIGNED NOT NULL,
	CONSTRAINT pk_conversations PRIMARY KEY (id),
	CONSTRAINT fk_conversations_user_id_users FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
	CONSTRAINT fk_conversations_bot_id_bots FOREIGN KEY(bot_id) REFERENCES bots (id) ON DELETE SET NULL,
	CONSTRAINT fk_conversations_provider_id_providers FOREIGN KEY(provider_id) REFERENCES providers (id) ON DELETE SET NULL
)ENGINE=InnoDB CHARSET=utf8mb4;

CREATE INDEX ix_conversations_user ON conversations (user_id, id);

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
