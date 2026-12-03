import { MigrationBuilder } from 'node-pg-migrate';

/**
 * Phase 2 experiment tracking schema.
 *
 * The compiled migration already exists in deployments, but the TypeScript
 * source was missing from the repository. Restoring it keeps node-pg-migrate's
 * migration order check valid and makes fresh installs reproducible.
 */
export function up(pgm: MigrationBuilder): void {
  pgm.createTable('experiments', {
    id: { type: 'uuid', primaryKey: true, default: pgm.func('uuid_generate_v4()') },
    project_id: { type: 'uuid', notNull: true, references: 'projects(id)', onDelete: 'CASCADE' },
    project_version_id: { type: 'uuid', references: 'project_versions(id)', onDelete: 'SET NULL' },
    environment_id: { type: 'uuid', references: 'environments(id)', onDelete: 'SET NULL' },
    name: { type: 'varchar(255)', notNull: true },
    status: { type: 'varchar(32)', notNull: true, default: 'created' },
    workload_config: { type: 'jsonb', notNull: true, default: '{}' },
    started_at: { type: 'timestamptz' },
    ended_at: { type: 'timestamptz' },
    created_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') }
  });

  pgm.createTable('experiment_faults', {
    id: { type: 'uuid', primaryKey: true, default: pgm.func('uuid_generate_v4()') },
    experiment_id: {
      type: 'uuid',
      notNull: true,
      references: 'experiments(id)',
      onDelete: 'CASCADE'
    },
    target_service: { type: 'varchar(255)', notNull: true },
    fault_type: { type: 'varchar(64)', notNull: true },
    intensity: { type: 'jsonb', notNull: true },
    duration_seconds: { type: 'integer', notNull: true },
    started_at: { type: 'timestamptz' },
    ended_at: { type: 'timestamptz' },
    ground_truth: { type: 'jsonb', notNull: true, default: '{}' },
    status: { type: 'varchar(32)', notNull: true, default: 'scheduled' }
  });

  pgm.createTable('experiment_telemetry_refs', {
    id: { type: 'uuid', primaryKey: true, default: pgm.func('uuid_generate_v4()') },
    experiment_id: {
      type: 'uuid',
      notNull: true,
      references: 'experiments(id)',
      onDelete: 'CASCADE'
    },
    source: { type: 'varchar(64)', notNull: true },
    reference: { type: 'text', notNull: true },
    captured_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') },
    metadata: { type: 'jsonb', notNull: true, default: '{}' }
  });

  pgm.createTable('experiment_rca_results', {
    id: { type: 'uuid', primaryKey: true, default: pgm.func('uuid_generate_v4()') },
    experiment_id: {
      type: 'uuid',
      notNull: true,
      references: 'experiments(id)',
      onDelete: 'CASCADE'
    },
    created_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') },
    method: { type: 'varchar(64)', notNull: true },
    predictions: { type: 'jsonb', notNull: true },
    service_priorities: { type: 'jsonb', notNull: true }
  });

  pgm.createTable('experiment_execution_logs', {
    id: { type: 'bigserial', primaryKey: true },
    experiment_id: {
      type: 'uuid',
      notNull: true,
      references: 'experiments(id)',
      onDelete: 'CASCADE'
    },
    created_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') },
    level: { type: 'varchar(16)', notNull: true, default: 'info' },
    event: { type: 'varchar(128)', notNull: true },
    details: { type: 'jsonb', notNull: true, default: '{}' }
  });

  pgm.createIndex('experiments', ['project_id', 'created_at']);
  pgm.createIndex('experiment_faults', 'experiment_id');
  pgm.createIndex('experiment_telemetry_refs', 'experiment_id');
  pgm.createIndex('experiment_rca_results', ['experiment_id', 'created_at']);
}

export function down(pgm: MigrationBuilder): void {
  pgm.dropTable('experiment_execution_logs');
  pgm.dropTable('experiment_rca_results');
  pgm.dropTable('experiment_telemetry_refs');
  pgm.dropTable('experiment_faults');
  pgm.dropTable('experiments');
}
