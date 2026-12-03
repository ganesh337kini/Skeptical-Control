import { MigrationBuilder } from 'node-pg-migrate';

export function up(pgm: MigrationBuilder): void {
  pgm.createTable('control_runs', {
    id: {
      type: 'uuid',
      primaryKey: true,
      default: pgm.func('gen_random_uuid()')
    },
    experiment_id: {
      type: 'varchar(255)',
      notNull: true,
      unique: true
    },
    experiment_name: {
      type: 'varchar(255)'
    },
    user_id: {
      type: 'uuid',
      references: 'users(id)',
      onDelete: 'SET NULL'
    },
    environment_mode: {
      type: 'varchar(50)',
      notNull: true,
      default: 'isolated'
    },
    status: {
      type: 'varchar(50)',
      notNull: true,
      default: 'completed'
    },
    final_decision: {
      type: 'varchar(50)'
    },
    selected_service: {
      type: 'varchar(255)'
    },
    selected_mitigation: {
      type: 'varchar(100)'
    },
    run_payload: {
      type: 'jsonb',
      notNull: true,
      default: '{}'
    },
    result: {
      type: 'jsonb',
      notNull: true,
      default: '{}'
    },
    started_at: {
      type: 'timestamptz'
    },
    completed_at: {
      type: 'timestamptz'
    },
    created_at: {
      type: 'timestamptz',
      notNull: true,
      default: pgm.func('now()')
    },
    updated_at: {
      type: 'timestamptz',
      notNull: true,
      default: pgm.func('now()')
    }
  });

  pgm.createIndex('control_runs', 'experiment_id');
  pgm.createIndex('control_runs', 'user_id');
  pgm.createIndex('control_runs', 'created_at');

  pgm.createTable('control_run_steps', {
    id: {
      type: 'uuid',
      primaryKey: true,
      default: pgm.func('gen_random_uuid()')
    },
    run_id: {
      type: 'uuid',
      notNull: true,
      references: 'control_runs(id)',
      onDelete: 'CASCADE'
    },
    step_index: {
      type: 'integer',
      notNull: true
    },
    decision: {
      type: 'varchar(50)',
      notNull: true
    },
    hypothesis_service: {
      type: 'varchar(255)'
    },
    mitigation: {
      type: 'varchar(100)'
    },
    result: {
      type: 'jsonb',
      notNull: true,
      default: '{}'
    },
    created_at: {
      type: 'timestamptz',
      notNull: true,
      default: pgm.func('now()')
    }
  });

  pgm.createIndex('control_run_steps', 'run_id');
  pgm.createIndex('control_run_steps', ['run_id', 'step_index'], { unique: true });

  pgm.createTable('control_run_beliefs', {
    id: {
      type: 'uuid',
      primaryKey: true,
      default: pgm.func('gen_random_uuid()')
    },
    run_id: {
      type: 'uuid',
      notNull: true,
      references: 'control_runs(id)',
      onDelete: 'CASCADE'
    },
    service: {
      type: 'varchar(255)',
      notNull: true
    },
    alpha: {
      type: 'numeric(14, 6)',
      notNull: true
    },
    beta: {
      type: 'numeric(14, 6)',
      notNull: true
    },
    mean: {
      type: 'numeric(10, 6)',
      notNull: true
    },
    ci_low: {
      type: 'numeric(10, 6)',
      notNull: true
    },
    ci_high: {
      type: 'numeric(10, 6)',
      notNull: true
    },
    status: {
      type: 'varchar(50)',
      notNull: true
    },
    belief_history: {
      type: 'jsonb',
      notNull: true,
      default: '[]'
    },
    observed_outcomes: {
      type: 'jsonb',
      notNull: true,
      default: '[]'
    },
    created_at: {
      type: 'timestamptz',
      notNull: true,
      default: pgm.func('now()')
    }
  });

  pgm.createIndex('control_run_beliefs', 'run_id');
  pgm.createIndex('control_run_beliefs', ['run_id', 'service'], { unique: true });

  pgm.createTable('control_run_metrics', {
    id: {
      type: 'uuid',
      primaryKey: true,
      default: pgm.func('gen_random_uuid()')
    },
    run_id: {
      type: 'uuid',
      notNull: true,
      references: 'control_runs(id)',
      onDelete: 'CASCADE'
    },
    step_index: {
      type: 'integer'
    },
    phase: {
      type: 'varchar(20)',
      notNull: true
    },
    source: {
      type: 'varchar(100)',
      notNull: true,
      default: 'real-testbed-workload'
    },
    metrics: {
      type: 'jsonb',
      notNull: true
    },
    captured_at: {
      type: 'timestamptz'
    }
  });

  pgm.createIndex('control_run_metrics', 'run_id');
  pgm.createIndex('control_run_metrics', ['run_id', 'step_index', 'phase']);

  pgm.createTable('control_run_safety_events', {
    id: {
      type: 'uuid',
      primaryKey: true,
      default: pgm.func('gen_random_uuid()')
    },
    run_id: {
      type: 'uuid',
      notNull: true,
      references: 'control_runs(id)',
      onDelete: 'CASCADE'
    },
    at: {
      type: 'timestamptz'
    },
    kind: {
      type: 'varchar(100)',
      notNull: true
    },
    reason: {
      type: 'text'
    },
    details: {
      type: 'jsonb',
      notNull: true,
      default: '{}'
    }
  });

  pgm.createIndex('control_run_safety_events', 'run_id');
}

export function down(pgm: MigrationBuilder): void {
  pgm.dropTable('control_run_safety_events');
  pgm.dropTable('control_run_metrics');
  pgm.dropTable('control_run_beliefs');
  pgm.dropTable('control_run_steps');
  pgm.dropTable('control_runs');
}
