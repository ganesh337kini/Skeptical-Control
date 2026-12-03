import { MigrationBuilder } from 'node-pg-migrate';

/**
 * Phase 4 corruption levels are fractional (0, 0.25, 0.5, 0.75), so the
 * research_experiments.corruption_level column must hold real numbers rather
 * than integers. Widening integer -> double precision is lossless for the
 * existing 0/1 values.
 */
export function up(pgm: MigrationBuilder): void {
  pgm.alterColumn('research_experiments', 'corruption_level', {
    type: 'double precision',
    notNull: true,
    default: 0,
  });
}

export function down(pgm: MigrationBuilder): void {
  pgm.alterColumn('research_experiments', 'corruption_level', {
    type: 'integer',
    notNull: true,
    default: 0,
  });
}
