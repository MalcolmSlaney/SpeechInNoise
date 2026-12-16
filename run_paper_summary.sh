# Compute all the summaries from the ASR results.
# By default, use Emily's reratings; set COPY_RERATINGS=0 to use each model's
# experiments.db directly, without copying ratings or requiring RERATINGS_DB.
# Set RERATINGS_DB to use a different local source database when copying.
# Each experiments_with_reratings.db is recreated from its original on every
# copying run. Do not run concurrently or while using the copied databases.

# Be sure to 
#   conda activate quicksin

set -e
shopt -s nullglob

run_dir=run_exp3a
copy_reratings=${COPY_RERATINGS-1}
reratings_db=${RERATINGS_DB:-experiments_emily.db}
model_args=()

case "$copy_reratings" in
    0|1) ;;
    *) echo "COPY_RERATINGS must be 0 or 1" >&2; exit 1 ;;
esac

if [[ "$copy_reratings" == 1 ]]; then
    if [[ ! -f "$reratings_db" ]]; then
        echo "Reratings database not found: $reratings_db" >&2
        exit 1
    fi

    # Encode URI-special characters and SQL quotes in the source path.
    source_path="$(cd "$(dirname "$reratings_db")" && pwd -P)/$(basename "$reratings_db")"
    source_path=${source_path//%/%25}
    source_path=${source_path//\?/%3F}
    source_path=${source_path//#/%23}
    source_path=${source_path//\'/\'\'}
fi

temporary_db=
cleanup() {
    if [[ -n "$temporary_db" && -f "$temporary_db" ]]; then
        rm -f -- "$temporary_db"
    fi
}
trap cleanup EXIT

for db in "$run_dir"/*/experiments.db; do
    experiment_dir=$(dirname "$db")
    model=$(basename "$experiment_dir")
    output_dir="$experiment_dir/asr_summary"
    copied_db="$experiment_dir/experiments_with_reratings.db"

    echo "Summarizing $model"

    summary_db="$db"
    if [[ "$copy_reratings" == 1 ]]; then
        if [[ "$reratings_db" -ef "$copied_db" ]]; then
            echo "Reratings source cannot be the output database: $copied_db" >&2
            exit 1
        fi
        for suffix in -wal -shm -journal; do
            if [[ -e "$copied_db$suffix" ]]; then
                echo "Close the copied database before replacing it: $copied_db$suffix" >&2
                exit 1
            fi
        done
        temporary_db=$(mktemp "$experiment_dir/.reratings.XXXXXX")
        backup_path=${temporary_db//\\/\\\\}
        backup_path=${backup_path//\"/\\\"}
        sqlite3 -bail -readonly "$db" ".backup \"$backup_path\""

        sqlite3 -bail "$temporary_db" <<SQL
-- main is the temporary copy of the model database; source is Emily's
-- reratings database. Enforce references to existing users and recordings.
PRAGMA foreign_keys = ON;
ATTACH DATABASE 'file:$source_path?mode=ro' AS source;

-- Replace the data as one transaction, so an error rolls back all changes.
BEGIN IMMEDIATE;

-- A zero inserted into this table violates the check and stops sqlite3.
-- This prevents the copy if a reviewer or recording identity differs.
CREATE TEMP TABLE identity_check (
    valid INTEGER CONSTRAINT "reviewer or recording identity mismatch" CHECK (valid = 1)
);

-- Each rating's labeler must exist in the source. If that ID already exists
-- in the copy, its username must match; otherwise its username must not
-- already belong to a different user in the copy.
INSERT INTO identity_check
SELECT NOT EXISTS (
    SELECT 1 FROM source.review_annotations r
    LEFT JOIN source.users su ON su.id = r.labeler
    LEFT JOIN main.users du ON du.id = r.labeler
    WHERE su.id IS NULL
       OR (du.id IS NOT NULL AND su.username != du.username)
       OR (du.id IS NULL AND EXISTS (
           SELECT 1 FROM main.users u WHERE u.username = su.username COLLATE NOCASE
       ))
);

-- Each rating's recording must exist in both databases and refer to the same
-- subject, trial, response file, and identifying trial metadata.
INSERT INTO identity_check
SELECT NOT EXISTS (
    SELECT 1 FROM source.review_annotations r
    LEFT JOIN source.audio_results sr ON sr.id = r.ref
    LEFT JOIN main.audio_results dr ON dr.id = r.ref
    LEFT JOIN source.users su ON su.id = sr.subject
    LEFT JOIN main.users du ON du.id = dr.subject
    LEFT JOIN source.audio_trials st ON st.id = sr.trial
    LEFT JOIN main.audio_trials dt ON dt.id = dr.trial
    WHERE sr.id IS NULL OR dr.id IS NULL OR su.id IS NULL OR du.id IS NULL
       OR st.id IS NULL OR dt.id IS NULL
       OR sr.subject IS NOT dr.subject OR su.username IS NOT du.username
       OR sr.trial IS NOT dr.trial OR sr.reply_filename IS NOT dr.reply_filename
       OR st.project IS NOT dt.project OR st.lang IS NOT dt.lang
       OR st.level_number IS NOT dt.level_number
       OR st.trial_number IS NOT dt.trial_number OR st.filename IS NOT dt.filename
);

-- Add reviewer users missing from the copy so the ratings' labeler foreign
-- keys remain valid. Existing users are not changed.
INSERT INTO main.users (id, username, ip, t)
SELECT DISTINCT u.id, u.username, u.ip, u.t
FROM source.users u JOIN source.review_annotations r ON r.labeler = u.id
WHERE NOT EXISTS (SELECT 1 FROM main.users d WHERE d.id = u.id);

-- Remove the old ratings and reviewer records from the copy only.
DELETE FROM main.review_annotations;
DELETE FROM main.reviewers;

-- Copy reviewer details and progress, followed by their individual ratings.
INSERT INTO main.reviewers (
    id, username, t, role, years_practicing,
    completed_tests, test_in_progress, remaining_tests,
    most_recent_subject, total_reviews, played_audio, notes,
    consent_form, test_type
)
SELECT
    id, username, t, role, years_practicing,
    completed_tests, test_in_progress, remaining_tests,
    most_recent_subject, total_reviews, played_audio, notes,
    consent_form, test_type
FROM source.reviewers;

INSERT INTO main.review_annotations (ref, data, labeler, unclear)
SELECT ref, data, labeler, unclear
FROM source.review_annotations;

-- Make the replacement permanent in the temporary copy.
COMMIT;

-- Report the number of reviewer records and ratings copied.
SELECT 'reviewers', COUNT(*) FROM main.reviewers
UNION ALL
SELECT 'review_annotations', COUNT(*) FROM main.review_annotations;
SQL
        mv -f -- "$temporary_db" "$copied_db"
        temporary_db=
        summary_db="$copied_db"
    fi

    python3 summarize_asr.py \
        --dbfile="$summary_db" \
        --output_dir="$output_dir" \
        --noninferiority_margin_db=1.0 \
        > "$experiment_dir/summarize_asr.log" 2>&1

    model_args+=(--model "$model" "$output_dir/recognition_all_srts.csv")
done

if (( ${#model_args[@]} == 0 )); then
    echo "No experiment databases found under $run_dir" >&2
    exit 1
fi

python3 compare_asr_models.py \
    "${model_args[@]}" \
    --output_dir="$run_dir/model_comparison"
