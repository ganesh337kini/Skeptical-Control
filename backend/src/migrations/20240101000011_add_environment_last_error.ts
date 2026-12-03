import { MigrationBuilder } from 'node-pg-migrate';

export function up(pgm: MigrationBuilder): void {
  pgm.addColumn('environments', {
    last_error: {
      type: 'text',
    },
  });
}

export function down(pgm: MigrationBuilder): void {
  pgm.dropColumn('environments', 'last_error');
}
