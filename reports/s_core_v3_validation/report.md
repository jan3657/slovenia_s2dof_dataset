# s_core_v3.0 visual validation (pre-run)

Sign-off gate for the full 64,626-crop build (spec §15: structural rasterisation is visually validated on a stratified sample).

## Build config

```json
{
  "version": "s_core_v3.0",
  "grid": 1024,
  "dist_clip_m": 255.0,
  "query_pad_m": 32.0,
  "channels": [
    "buildings",
    "roads_major",
    "roads_minor",
    "railways",
    "water",
    "structure_distance"
  ],
  "major_half": {
    "motorway": 12.0,
    "trunk": 10.0,
    "primary": 7.0,
    "secondary": 6.0,
    "motorway_link": 5.0,
    "trunk_link": 5.0,
    "primary_link": 5.0,
    "secondary_link": 5.0
  },
  "minor_half": {
    "tertiary": 5.0,
    "tertiary_link": 4.0,
    "unclassified": 4.0,
    "residential": 4.0,
    "living_street": 4.0,
    "road": 4.0,
    "busway": 4.0,
    "pedestrian": 3.0,
    "service": 2.5,
    "track": 2.0,
    "footway": 1.5,
    "path": 1.5,
    "cycleway": 1.5,
    "bridleway": 1.5,
    "steps": 1.5
  },
  "rail_half": {
    "rail": 3.5,
    "light_rail": 3.5,
    "subway": 3.5,
    "narrow_gauge": 3.0,
    "tram": 3.0,
    "funicular": 3.0
  },
  "waterway_half": {
    "river": 6.0,
    "canal": 4.0,
    "stream": 1.5,
    "ditch": 1.0,
    "drain": 1.0
  },
  "hidden": [
    "tunnel=yes",
    "tunnel=building_passage",
    "tunnel=culvert",
    "covered=yes"
  ]
}
```

## Known limitations to judge

- The store holds OSM *ways* only: multipolygon-relation geometry (large riverbanks, some lakes, courtyard buildings) is absent. Judge whether water/building coverage is acceptable on these overlays.
- Tunnels and covered ways are excluded on purpose.
- Buffer half-widths are the build_config values above.

## Crops

### swissimage_dop10__epsg2056__2618_1219

*ch_swisstopo: densest built-up (0.94)* — source `ch_swisstopo`, 2587 elements, fractions: buildings 0.2173, roads_major 0.0606, roads_minor 0.1805, railways 0.2421, water 0.0000

![swissimage_dop10__epsg2056__2618_1219](swissimage_dop10__epsg2056__2618_1219.png)

### swissimage_dop10__epsg2056__2555_1197

*ch_swisstopo: median built-up (0.07)* — source `ch_swisstopo`, 351 elements, fractions: buildings 0.0193, roads_major 0.0071, roads_minor 0.0541, railways 0.0000, water 0.0014

![swissimage_dop10__epsg2056__2555_1197](swissimage_dop10__epsg2056__2555_1197.png)

### dop20__epsg25832__606_5674

*de_niedersachsen: densest built-up (0.90)* — source `de_niedersachsen`, 640 elements, fractions: buildings 0.5853, roads_major 0.0000, roads_minor 0.0918, railways 0.0573, water 0.0079

![dop20__epsg25832__606_5674](dop20__epsg25832__606_5674.png)

### dop20__epsg25832__512_5674

*de_niedersachsen: median built-up (0.03)* — source `de_niedersachsen`, 233 elements, fractions: buildings 0.0115, roads_major 0.0000, roads_minor 0.0386, railways 0.0000, water 0.0007

![dop20__epsg25832__512_5674](dop20__epsg25832__512_5674.png)

### pnoa_ma__epsg25830__427_4357

*es_pnoa: densest built-up (0.98)* — source `es_pnoa`, 2267 elements, fractions: buildings 0.4288, roads_major 0.0042, roads_minor 0.2271, railways 0.0000, water 0.0002

![pnoa_ma__epsg25830__427_4357](pnoa_ma__epsg25830__427_4357.png)

### pnoa_ma__epsg25830__882_4554

*es_pnoa: median built-up (0.08)* — source `es_pnoa`, 144 elements, fractions: buildings 0.0049, roads_major 0.0359, roads_minor 0.0430, railways 0.0000, water 0.0013

![pnoa_ma__epsg25830__882_4554](pnoa_ma__epsg25830__882_4554.png)

### trueorto_1720__epsg32633__395_4937

*it_fvg: densest built-up (0.89)* — source `it_fvg`, 1582 elements, fractions: buildings 0.1167, roads_major 0.0823, roads_minor 0.2531, railways 0.0004, water 0.0000

![trueorto_1720__epsg32633__395_4937](trueorto_1720__epsg32633__395_4937.png)

### trueorto_1720__epsg32633__346_4988

*it_fvg: median built-up (0.05)* — source `it_fvg`, 292 elements, fractions: buildings 0.0262, roads_major 0.0027, roads_minor 0.0520, railways 0.0000, water 0.0044

![trueorto_1720__epsg32633__346_4988](trueorto_1720__epsg32633__346_4988.png)

### ortho25__epsg28992__77_443

*nl_pdok: densest built-up (0.93)* — source `nl_pdok`, 5566 elements, fractions: buildings 0.3920, roads_major 0.0327, roads_minor 0.2265, railways 0.0339, water 0.0001

![ortho25__epsg28992__77_443](ortho25__epsg28992__77_443.png)

### ortho25__epsg28992__244_461

*nl_pdok: median built-up (0.28)* — source `nl_pdok`, 252 elements, fractions: buildings 0.0577, roads_major 0.0293, roads_minor 0.0680, railways 0.0000, water 0.0088

![ortho25__epsg28992__244_461](ortho25__epsg28992__244_461.png)

### nz_imagery__epsg2193__1710_5775

*nz_linz: densest built-up (0.65)* — source `nz_linz`, 2277 elements, fractions: buildings 0.2257, roads_major 0.0377, roads_minor 0.1187, railways 0.0064, water 0.0021

![nz_imagery__epsg2193__1710_5775](nz_imagery__epsg2193__1710_5775.png)

### nz_imagery__epsg2193__1609_5176

*nz_linz: median built-up (0.00)* — source `nz_linz`, 20 elements, fractions: buildings 0.0000, roads_major 0.0262, roads_minor 0.0000, railways 0.0012, water 0.0000

![nz_imagery__epsg2193__1609_5176](nz_imagery__epsg2193__1609_5176.png)

### dof050__epsg3794__453_100

*si_dof: densest built-up (0.92)* — source `si_dof`, 1889 elements, fractions: buildings 0.2908, roads_major 0.0460, roads_minor 0.2093, railways 0.0038, water 0.0000

![dof050__epsg3794__453_100](dof050__epsg3794__453_100.png)

### dof050__epsg3794__523_127

*si_dof: median built-up (0.04)* — source `si_dof`, 229 elements, fractions: buildings 0.0191, roads_major 0.0209, roads_minor 0.0347, railways 0.0000, water 0.0028

![dof050__epsg3794__523_127](dof050__epsg3794__523_127.png)

### naip_pc__epsg26910__538_4084

*us_naip: densest built-up (0.99)* — source `us_naip`, 2698 elements, fractions: buildings 0.5166, roads_major 0.0842, roads_minor 0.1840, railways 0.0112, water 0.0000

![naip_pc__epsg26910__538_4084](naip_pc__epsg26910__538_4084.png)

### naip_pc__epsg26918__433_4295

*us_naip: median built-up (0.17)* — source `us_naip`, 224 elements, fractions: buildings 0.0197, roads_major 0.0000, roads_minor 0.0902, railways 0.0000, water 0.0015

![naip_pc__epsg26918__433_4295](naip_pc__epsg26918__433_4295.png)

### dop20__epsg25832__424_5756

*most water (1.00)* — source `de_niedersachsen`, 12 elements, fractions: buildings 0.0000, roads_major 0.0000, roads_minor 0.0000, railways 0.0000, water 1.0000

![dop20__epsg25832__424_5756](dop20__epsg25832__424_5756.png)

### dop20__epsg25832__592_5653

*railway present (probed)* — source `de_niedersachsen`, 1373 elements, fractions: buildings 0.0951, roads_major 0.0256, roads_minor 0.0923, railways 0.0008, water 0.0029

![dop20__epsg25832__592_5653](dop20__epsg25832__592_5653.png)

### naip_pc__epsg26910__480_4236

*no present store cells (expected empty)* — source `us_naip`, 0 elements, fractions: buildings 0.0000, roads_major 0.0000, roads_minor 0.0000, railways 0.0000, water 0.0000

![naip_pc__epsg26910__480_4236](naip_pc__epsg26910__480_4236.png)
