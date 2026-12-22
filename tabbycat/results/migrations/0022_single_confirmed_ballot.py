from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('results', '0021_repair_scored_bp_elimination_wins'),
    ]

    operations = [
        migrations.RunSQL(
            """
            LOCK TABLE results_ballotsubmission IN SHARE ROW EXCLUSIVE MODE;

            WITH ranked_ballots AS (
                SELECT id, ROW_NUMBER() OVER (
                    PARTITION BY debate_id
                    ORDER BY discarded, COALESCE(confirm_timestamp, timestamp) DESC, version DESC
                ) AS confirmation_rank
                FROM results_ballotsubmission
                WHERE confirmed
            )
            UPDATE results_ballotsubmission AS ballot
            SET confirmed = FALSE
            FROM ranked_ballots
            WHERE ballot.id = ranked_ballots.id AND ranked_ballots.confirmation_rank > 1;
            """,
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddConstraint(
            model_name='ballotsubmission',
            constraint=models.UniqueConstraint(
                fields=('debate',), condition=models.Q(confirmed=True),
                name='results_ballotsubmission_one_confirmed',
            ),
        ),
    ]
