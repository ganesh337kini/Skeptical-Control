import { MigrationBuilder } from 'node-pg-migrate';

/**
 * Research experiment persistence used by the backend's /api/research-db routes.
 *
 * This was originally written for Knex, but the repository migrates with
 * node-pg-migrate. It is expressed with the same schema so both the migration
 * runner and the TypeScript build remain compatible.
 */
export function up(pgm: MigrationBuilder): void {
  pgm.createTable('research_experiments', {
    id: { type: 'varchar(64)', primaryKey: true },
    project_id: { type: 'varchar(64)', notNull: true, default: 'testbed' },
    application_version: { type: 'varchar(64)', notNull: true, default: '1.0.0' },
    scenario: { type: 'varchar(64)', notNull: true },
    algorithm: { type: 'varchar(64)', notNull: true },
    fault_type: { type: 'varchar(64)', notNull: true, default: 'none' },
    target_service: { type: 'varchar(64)' },
    corruption_level: { type: 'integer', notNull: true, default: 0 },
    random_seed: { type: 'integer', notNull: true, default: 42 },
    status: { type: 'varchar(32)', notNull: true, default: 'completed' },
    fault_config: { type: 'jsonb', notNull: true, default: '{}' },
    workload_config: { type: 'jsonb', notNull: true, default: '{}' },
    controller_config: { type: 'jsonb', notNull: true, default: '{}' },
    rca_ranking: { type: 'jsonb', notNull: true, default: '[]' },
    corrupted_ranking: { type: 'jsonb', notNull: true, default: '[]' },
    corruption_config: { type: 'jsonb', notNull: true, default: '{}' },
    raw_metrics: { type: 'jsonb', notNull: true, default: '{}' },
    aggregated_metrics: { type: 'jsonb', notNull: true, default: '{}' },
    intervention_history: { type: 'jsonb', notNull: true, default: '[]' },
    belief_history: { type: 'jsonb', notNull: true, default: '[]' },
    safety_events: { type: 'jsonb', notNull: true, default: '[]' },
    final_outcome: { type: 'jsonb', notNull: true, default: '{}' },
    batch_id: { type: 'varchar(64)' },
    created_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') },
    updated_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') }
  });

  pgm.createIndex('research_experiments', 'batch_id');
  pgm.createIndex('research_experiments', ['scenario', 'algorithm']);

  pgm.createTable('research_batches', {
    id: { type: 'varchar(64)', primaryKey: true },
    name: { type: 'varchar(255)', notNull: true },
    status: { type: 'varchar(32)', notNull: true, default: 'completed' },
    config: { type: 'jsonb', notNull: true, default: '{}' },
    summary: { type: 'jsonb', notNull: true, default: '{}' },
    statistical_analysis: { type: 'jsonb', notNull: true, default: '{}' },
    created_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') },
    updated_at: { type: 'timestamptz', notNull: true, default: pgm.func('now()') }
  });
}

export function down(pgm: MigrationBuilder): void {
  pgm.dropTable('research_batches');
  pgm.dropTable('research_experiments');
}
