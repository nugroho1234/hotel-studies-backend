-- Rolled-back check of the not-a-guest flag. Uses existing coders/lead and three dev reviews; nothing persists.
BEGIN;
CREATE TEMP TABLE ctx AS
  SELECT (SELECT array_agg(user_id ORDER BY user_id) FROM (SELECT user_id FROM profiles WHERE role='coder' ORDER BY user_id LIMIT 2) c) AS coders,
         (SELECT user_id FROM profiles WHERE role='lead' LIMIT 1) AS lead,
         (SELECT array_agg(review_id ORDER BY review_id) FROM (SELECT review_id FROM reviews WHERE gold_set='dev_set' AND NOT round_closed ORDER BY review_id LIMIT 3) x) AS revs;
GRANT SELECT ON ctx TO authenticated;
DO $$ DECLARE c ctx; BEGIN SELECT * INTO c FROM ctx;
  IF array_length(c.coders,1) < 2 OR c.lead IS NULL OR array_length(c.revs,1) < 3 THEN RAISE EXCEPTION 'need 2 coders, 1 lead, 3 dev reviews'; END IF;
  INSERT INTO agreed_phrases (review_id, start_offset, end_offset, phrase_text) SELECT r, 0, 1, 'x' FROM unnest(c.revs) r;
  UPDATE label_access SET is_open = true WHERE set_name = 'dev';
END $$;
SET LOCAL role authenticated;

-- coder A: tick r1, r2 ; coder B: tick r1 only. Both finish r1, r2; only A finishes r3 afterwards (tick must then lock).
SELECT set_config('request.jwt.claims', json_build_object('sub', (SELECT coders[1] FROM ctx), 'role', 'authenticated')::text, true);
SELECT set_not_guest(revs[1], true) FROM ctx;
SELECT set_not_guest(revs[2], true) FROM ctx;
SELECT set_not_guest(revs[3], false) FROM ctx;
DO $$ DECLARE c ctx; ok boolean; BEGIN SELECT * INTO c FROM ctx;
  SELECT bool_and(not_guest = (review_id <> c.revs[3])) INTO ok FROM label_queue('dev') WHERE review_id = ANY (c.revs);
  IF NOT coalesce(ok, false) THEN RAISE EXCEPTION 'label_queue.not_guest does not show the coder tick'; END IF;
END $$;
SELECT set_config('request.jwt.claims', json_build_object('sub', (SELECT coders[2] FROM ctx), 'role', 'authenticated')::text, true);
SELECT set_not_guest(revs[1], true) FROM ctx;
DO $$ DECLARE c ctx; BEGIN SELECT * INTO c FROM ctx;
  IF EXISTS (SELECT 1 FROM label_queue('dev') WHERE review_id = c.revs[2] AND not_guest) THEN RAISE EXCEPTION 'coder B sees the tick of coder A'; END IF;
END $$;

-- submissions (as superuser): both finish r1 and r2; A only finishes r3
RESET role;
INSERT INTO label_submissions (review_id, coder) SELECT r, c FROM ctx, unnest(revs[1:2]) r, unnest(coders) c;
INSERT INTO label_submissions (review_id, coder) SELECT revs[3], coders[1] FROM ctx;
SET LOCAL role authenticated;

SELECT set_config('request.jwt.claims', json_build_object('sub', (SELECT coders[1] FROM ctx), 'role', 'authenticated')::text, true);
DO $$ DECLARE c ctx; BEGIN SELECT * INTO c FROM ctx;
  BEGIN PERFORM set_not_guest(c.revs[3], true); RAISE EXCEPTION 'tick after finishing was accepted';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM = 'tick after finishing was accepted' THEN RAISE; END IF; END;
  IF (SELECT is_flag FROM not_guest_flags WHERE review_id = c.revs[3] AND coder = c.coders[1]) THEN RAISE EXCEPTION 'locked tick changed'; END IF;
END $$;

-- lead
SELECT set_config('request.jwt.claims', json_build_object('sub', (SELECT lead FROM ctx), 'role', 'authenticated')::text, true);
DO $$ DECLARE c ctx; n integer; r record; BEGIN SELECT * INTO c FROM ctx;
  BEGIN PERFORM save_not_guest_gold(c.revs[3], c.coders[1], c.coders[2], false, 'x'); RAISE EXCEPTION 'gold accepted with an unfinished coder';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM = 'gold accepted with an unfinished coder' THEN RAISE; END IF; END;
  SELECT * INTO r FROM not_guest_agreement('dev', c.coders[1], c.coders[2]);
  IF (r.both_yes, r.both_no, r.disagree) <> (1, 0, 1) OR r.agreement <> 0.5 THEN RAISE EXCEPTION 'agreement wrong: %', r; END IF;
  n := accept_identical_not_guest('dev', c.coders[1], c.coders[2]);
  IF n <> 1 THEN RAISE EXCEPTION 'accept_identical copied % reviews, expected 1', n; END IF;
  IF NOT (SELECT is_flag AND by_coders FROM not_guest_gold WHERE review_id = c.revs[1]) THEN RAISE EXCEPTION 'both-yes review not copied'; END IF;
  IF EXISTS (SELECT 1 FROM not_guest_gold WHERE review_id = c.revs[2]) THEN RAISE EXCEPTION 'split review was copied'; END IF;
  BEGIN PERFORM save_not_guest_gold(c.revs[2], c.coders[1], c.coders[2], true, ' '); RAISE EXCEPTION 'differing decision accepted without reason';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM LIKE 'differing%' THEN RAISE; END IF; END;
  PERFORM save_not_guest_gold(c.revs[2], c.coders[1], c.coders[2], true, 'lead sides with A');
  IF NOT (SELECT is_flag AND NOT by_coders AND reason = 'lead sides with A' FROM not_guest_gold WHERE review_id = c.revs[2]) THEN RAISE EXCEPTION 'gold decision not stored'; END IF;
  RAISE NOTICE 'not-a-guest checks passed';
END $$;
ROLLBACK;
