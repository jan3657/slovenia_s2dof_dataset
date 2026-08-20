# Dataset Integrity Report — spec v4 §15

Generated: 2026-08-20T14:28:50.266788+00:00  
Corpus: 64626 crops (`sd35_v1`)  
**Certification: PASS**

## Gates

| Gate | Pass | Detail |
| --- | --- | --- |
| census_accounted | ✅ | 7/7 sidecars present, all_accounted=True |
| census_final | ✅ | no temporary (joined) statuses remain |
| geometry | ✅ | worst anchored err 0.0 m, worst slack 70.75807738990989 m on 398 payloads |
| determinism | ✅ | lr_synth 20/20, semantic 20/20 reproduced |
| non_mutation | ✅ | 64626 PNGs match the 2026-08-18 manifest (paths+sizes) and all 5 frozen-file checksums reproduce |
| s2_coverage | ✅ | ok-rate 0.9987 vs target 0.9 |
| caption_budget | ✅ | 0 over budget, 0 rule violations |

## Census

| Sidecar | Rows | Statuses | Unaccounted | Non-final |
| --- | --- | --- | --- | --- |
| dem_v1 | 64626 | rejected: 5, usable: 64621 | 0 | 0 |
| screen_v1 | 64626 | usable: 64626 | 0 | 0 |
| s_core_v3 | 64626 | usable: 64626 | 0 | 0 |
| s2stack_v1 | 64626 | ok: 64539, rejected: 87 | 0 | 0 |
| lr_synth_v2 | 64626 | usable: 64626 | 0 | 0 |
| semantic_v1 | 64626 | usable: 64626 | 0 | 0 |
| qc_hr_assisted_v1 | 64626 | missing: 87, usable: 64539 | 0 | 0 |

## Geometry validation

- payloads checked: 398 (tolerance 0.5 m = 0.5 HR px)
- worst HR-anchored error: 0.0 m
- worst native-grid containment slack: 70.75807738990989 m (negative would mean the HR footprint leaves the S2 window)
- worst native-lattice offset: 0.0 m

## Determinism

- lr_synth_v2: 20/20 payload checksums reproduced from recorded inputs
- semantic_v1: 20/20 record hashes + captions reproduced from recorded inputs

## Non-mutation

- 64626 PNGs match the 2026-08-18 manifest (paths+sizes) and all 5 frozen-file checksums reproduce

## Realised statistics

```json
{
  "generated_utc": "2026-08-20T14:28:50.262902+00:00",
  "per_sidecar": {
    "dem_v1": {
      "present": true,
      "status_counts": {
        "usable": 64621,
        "rejected": 5
      },
      "reason_counts": {
        "no_measurement": 5
      },
      "terrain_class_counts": {
        "flat": 29601,
        "rolling": 20512,
        "steep": 8434,
        "hilly": 6074
      },
      "slope_p50_deg_p50": 2.816
    },
    "screen_v1": {
      "present": true,
      "status_counts": {
        "usable": 64626
      },
      "reason_counts": {},
      "n_flagged": 437
    },
    "s_core_v3": {
      "present": true,
      "status_counts": {
        "usable": 64626
      },
      "reason_counts": {}
    },
    "s2stack_v1": {
      "present": true,
      "status_counts": {
        "ok": 64539,
        "rejected": 87
      },
      "reason_counts": {
        "pre_s2_epoch": 87
      },
      "valid_frame_count_p50": 10.0,
      "change_suspect_rate": 0.09710407660484359
    },
    "lr_synth_v2": {
      "present": true,
      "status_counts": {
        "usable": 64626
      },
      "reason_counts": {}
    },
    "semantic_v1": {
      "present": true,
      "status_counts": {
        "usable": 64626
      },
      "reason_counts": {},
      "usable_fraction": 1.0,
      "n_facts_confirmed_mean": 10.627456441679819
    },
    "qc_hr_assisted_v1": {
      "present": true,
      "status_counts": {
        "usable": 64539,
        "missing": 87
      },
      "reason_counts": {
        "stack_rejected": 87
      },
      "abs_shift_m_p50": 8.01,
      "abs_shift_m_p90": 15.75,
      "evaluation_only": true
    }
  },
  "s2_ok_rate": 0.9986537925912171,
  "captions": {
    "n_rows": 64626,
    "n_over_budget": 0,
    "n_rule_violations": 0,
    "max_tokens": {
      "caption_hr_tokens_clip": 44,
      "caption_hr_tokens_t5": 143,
      "caption_deploy_tokens_clip": 35,
      "caption_deploy_tokens_t5": 62
    },
    "limits": {
      "clip": 77,
      "t5": 154
    },
    "policy_versions": {
      "captions_v4.1-observer": 64626
    }
  }
}
```
