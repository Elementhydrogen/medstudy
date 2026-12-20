// Pure-GPU WebGL 3D Biomechanical Gull Flock + 32° AM Halftone
(function () {
/**
 * Procedural 3D Seagull Geometry Builder (ES5-compatible, no module syntax).
 *
 * Local-space convention:
 *   +Z : Beak / forward (z = +0.48 at beak tip)
 *   -Z : Tail / aft (z in [-0.34, -0.52])
 *   +Y : Dorsal / up
 *   +X : Right wing (x = +1.30 at primary tip)
 *   -X : Left wing  (x = -1.30 at primary tip)
 *
 * Interleaved vertex layout (9 floats per vertex):
 *   [px, py, pz, nx, ny, nz, side, spanU, partId]
 *   - partId: 0 = body/head/beak, 1 = wing, 2 = tail
 *   - side:  -1 = left wing, +1 = right wing, 0 = body/tail
 *   - spanU: 0.0 at wing root -> 1.0 at primary wingtip (0.0 for body/tail)
 */
function buildGullGeometry() {
  var FLOATS_PER_VERTEX = 9;
  var positions = [];
  var normals = [];
  var sides = [];
  var spanUs = [];
  var partIds = [];
  var indices = [];

  function addVertex(px, py, pz, side, spanU, partId) {
    var idx = positions.length / 3;
    positions.push(px, py, pz);
    normals.push(0, 0, 0);
    sides.push(side);
    spanUs.push(spanU);
    partIds.push(partId);
    return idx;
  }

  function addTri(a, b, c) {
    indices.push(a, b, c);
  }

  // Accumulate area-weighted face normals onto vertices
  function accumulateNormals(startIndexOffset) {
    var i, a, b, c;
    var ax, ay, az, bx, by, bz, cx, cy, cz;
    var ux, uy, uz, vx, vy, vz, nx, ny, nz;
    for (i = startIndexOffset; i < indices.length; i += 3) {
      a = indices[i];
      b = indices[i + 1];
      c = indices[i + 2];

      ax = positions[a * 3];
      ay = positions[a * 3 + 1];
      az = positions[a * 3 + 2];
      bx = positions[b * 3];
      by = positions[b * 3 + 1];
      bz = positions[b * 3 + 2];
      cx = positions[c * 3];
      cy = positions[c * 3 + 1];
      cz = positions[c * 3 + 2];

      ux = bx - ax;
      uy = by - ay;
      uz = bz - az;
      vx = cx - ax;
      vy = cy - ay;
      vz = cz - az;

      nx = uy * vz - uz * vy;
      ny = uz * vx - ux * vz;
      nz = ux * vy - uy * vx;

      normals[a * 3] += nx;
      normals[a * 3 + 1] += ny;
      normals[a * 3 + 2] += nz;
      normals[b * 3] += nx;
      normals[b * 3 + 1] += ny;
      normals[b * 3 + 2] += nz;
      normals[c * 3] += nx;
      normals[c * 3 + 1] += ny;
      normals[c * 3 + 2] += nz;
    }
  }

  // =========================================================================
  // 1. LOFTED 3D FUSIFORM BODY (partId = 0): 10 rings x 10 radial segments
  // =========================================================================
  (function buildBody() {
    var RADIAL_SEGS = 10;
    // [z, centerY, radiusX, radiusY]
    var rings = [
      [0.48,  0.042, 0.003, 0.003],  // 0: pointed beak tip
      [0.41,  0.048, 0.015, 0.017],  // 1: beak base / culmen
      [0.34,  0.060, 0.035, 0.039],  // 2: rounded head / forehead
      [0.27,  0.055, 0.038, 0.041],  // 3: nape / back of head
      [0.19,  0.035, 0.035, 0.037],  // 4: slender S-neck
      [0.10,  0.018, 0.068, 0.064],  // 5: upper breast / shoulder
      [0.00,  0.002, 0.088, 0.078],  // 6: full chest / belly
      [-0.11, 0.000, 0.078, 0.068],  // 7: mid-torso
      [-0.23, 0.004, 0.050, 0.042],  // 8: rear torso
      [-0.34, 0.008, 0.024, 0.018]   // 9: tapered tail root
    ];

    var ringStart = [];
    var r, j, theta, px, py, pz;
    var indexOffset = indices.length;

    for (r = 0; r < rings.length; r++) {
      ringStart.push(positions.length / 3);
      for (j = 0; j < RADIAL_SEGS; j++) {
        theta = (j / RADIAL_SEGS) * Math.PI * 2.0;
        px = rings[r][2] * Math.sin(theta);
        py = rings[r][1] + rings[r][3] * Math.cos(theta);
        pz = rings[r][0];
        addVertex(px, py, pz, 0.0, 0.0, 0.0);
      }
    }

    // Loft quads between adjacent rings
    var jNext, v00, v01, v10, v11;
    for (r = 0; r < rings.length - 1; r++) {
      for (j = 0; j < RADIAL_SEGS; j++) {
        jNext = (j + 1) % RADIAL_SEGS;
        v00 = ringStart[r] + j;
        v01 = ringStart[r] + jNext;
        v10 = ringStart[r + 1] + j;
        v11 = ringStart[r + 1] + jNext;
        addTri(v00, v01, v10);
        addTri(v01, v11, v10);
      }
    }

    // Front beak apex cap (z = +0.48)
    var beakApex = addVertex(0.0, rings[0][1], rings[0][0], 0.0, 0.0, 0.0);
    for (j = 0; j < RADIAL_SEGS; j++) {
      jNext = (j + 1) % RADIAL_SEGS;
      addTri(beakApex, ringStart[0] + jNext, ringStart[0] + j);
    }

    // Rear tail root cap (z = -0.34)
    var lastRing = rings.length - 1;
    var tailApex = addVertex(0.0, rings[lastRing][1], rings[lastRing][0], 0.0, 0.0, 0.0);
    for (j = 0; j < RADIAL_SEGS; j++) {
      jNext = (j + 1) % RADIAL_SEGS;
      addTri(tailApex, ringStart[lastRing] + j, ringStart[lastRing] + jNext);
    }

    accumulateNormals(indexOffset);
  })();

  // =========================================================================
  // 2. SMOOTHLY ROUNDED GULL WEDGE TAIL (partId = 2): z in [-0.34, -0.52]
  // =========================================================================
  (function buildTail() {
    var LENGTH_SEGS = 5;
    var WIDTH_SEGS = 7;
    // [zBase, halfWidth, halfThickness]
    var stations = [
      [-0.340, 0.024, 0.011],
      [-0.385, 0.052, 0.009],
      [-0.430, 0.078, 0.007],
      [-0.475, 0.098, 0.004],
      [-0.520, 0.110, 0.002]
    ];

    var upperGrid = [];
    var lowerGrid = [];
    var s, k, w, zBase, hw, ht, px, pyUp, pyLo, pz;
    var indexOffsetUpper, indexOffsetLower;

    for (s = 0; s < LENGTH_SEGS; s++) {
      upperGrid.push([]);
      lowerGrid.push([]);
      zBase = stations[s][0];
      hw = stations[s][1];
      ht = stations[s][2];
      var frac = s / (LENGTH_SEGS - 1);

      for (k = 0; k < WIDTH_SEGS; k++) {
        w = -1.0 + 2.0 * (k / (WIDTH_SEGS - 1));
        px = hw * w;
        // Gently rounded rear wedge contour (stays strictly within [-0.34, -0.52])
        pz = -0.34 + (zBase + 0.34) * (1.0 - 0.10 * w * w);
        var camberY = 0.008 + 0.004 * frac * (1.0 - w * w);
        var thick = ht * (1.0 - 0.55 * w * w);
        pyUp = camberY + thick;
        pyLo = camberY - thick;

        upperGrid[s].push(addVertex(px, pyUp, pz, 0.0, 0.0, 2.0));
        lowerGrid[s].push(addVertex(px, pyLo, pz, 0.0, 0.0, 2.0));
      }
    }

    // Upper surface (+Y normals)
    indexOffsetUpper = indices.length;
    for (s = 0; s < LENGTH_SEGS - 1; s++) {
      for (k = 0; k < WIDTH_SEGS - 1; k++) {
        addTri(upperGrid[s][k], upperGrid[s][k + 1], upperGrid[s + 1][k]);
        addTri(upperGrid[s][k + 1], upperGrid[s + 1][k + 1], upperGrid[s + 1][k]);
      }
    }
    accumulateNormals(indexOffsetUpper);

    // Lower surface (-Y normals)
    indexOffsetLower = indices.length;
    for (s = 0; s < LENGTH_SEGS - 1; s++) {
      for (k = 0; k < WIDTH_SEGS - 1; k++) {
        addTri(lowerGrid[s][k], lowerGrid[s + 1][k], lowerGrid[s][k + 1]);
        addTri(lowerGrid[s][k + 1], lowerGrid[s + 1][k], lowerGrid[s + 1][k + 1]);
      }
    }
    accumulateNormals(indexOffsetLower);
  })();

  // =========================================================================
  // 3. 16-STATION CAMBERED 3D GULL WINGS (partId = 1, left & right)
  // =========================================================================
  function buildWing(side) {
    var SPAN_STATIONS = 16;
    var CHORD_SEGS = 7;

    var upperGrid = [];
    var lowerGrid = [];
    var i, j, u, t, s;
    var absX, px, zLE, chord, yBase, maxCamber, thickRatio;
    var camber, halfThick, pz, pyUp, pyLo;
    var indexOffsetUpper, indexOffsetLower;

    for (i = 0; i < SPAN_STATIONS; i++) {
      u = i / (SPAN_STATIONS - 1);
      upperGrid.push([]);
      lowerGrid.push([]);

      // Spanwise X from 0.09 at root to 1.30 at primary tip
      absX = 0.09 + 1.21 * u;
      px = side * absX;

      // Planform: gentle forward sweep to wrist (u = 0.45, z = +0.10),
      // then graceful crescent sweep-back to slender pointed tip (u = 1.0, z = -0.26)
      if (u <= 0.45) {
        t = u / 0.45;
        zLE = 0.06 + 0.04 * (3.0 * t * t - 2.0 * t * t * t);
        chord = 0.24 - 0.03 * (3.0 * t * t - 2.0 * t * t * t);
        yBase = 0.025 + 0.050 * Math.sin(t * Math.PI * 0.5);
      } else {
        t = (u - 0.45) / 0.55;
        zLE = 0.10 - 0.36 * Math.pow(t, 1.55);
        chord = 0.21 * (1.0 - 0.88 * Math.pow(t, 1.35));
        yBase = 0.075 - 0.030 * (t * t);
      }

      maxCamber = 0.08 * chord * (1.0 - 0.4 * u);
      thickRatio = 0.11 * (1.0 - 0.65 * u);

      for (j = 0; j < CHORD_SEGS; j++) {
        // Cosine-clustered chord parameter for smoother leading edge
        s = 0.5 * (1.0 - Math.cos((j / (CHORD_SEGS - 1)) * Math.PI));
        pz = zLE - s * chord;

        camber = maxCamber * 4.0 * s * (1.0 - s);
        // NACA 4-digit closed trailing-edge thickness distribution
        halfThick = 5.0 * thickRatio * chord * (
          0.2969 * Math.sqrt(s) -
          0.1260 * s -
          0.3516 * s * s +
          0.2843 * s * s * s -
          0.1036 * s * s * s * s
        );
        if (halfThick < 0.0) {
          halfThick = 0.0;
        }

        pyUp = yBase + camber + halfThick;
        pyLo = yBase + camber - halfThick;

        upperGrid[i].push(addVertex(px, pyUp, pz, side, u, 1.0));
        lowerGrid[i].push(addVertex(px, pyLo, pz, side, u, 1.0));
      }
    }

    // Upper surface (+Y outward normals)
    indexOffsetUpper = indices.length;
    for (i = 0; i < SPAN_STATIONS - 1; i++) {
      for (j = 0; j < CHORD_SEGS - 1; j++) {
        if (side > 0) {
          addTri(upperGrid[i][j], upperGrid[i + 1][j], upperGrid[i][j + 1]);
          addTri(upperGrid[i + 1][j], upperGrid[i + 1][j + 1], upperGrid[i][j + 1]);
        } else {
          addTri(upperGrid[i][j], upperGrid[i][j + 1], upperGrid[i + 1][j]);
          addTri(upperGrid[i + 1][j], upperGrid[i][j + 1], upperGrid[i + 1][j + 1]);
        }
      }
    }
    accumulateNormals(indexOffsetUpper);

    // Lower surface (-Y outward normals)
    indexOffsetLower = indices.length;
    for (i = 0; i < SPAN_STATIONS - 1; i++) {
      for (j = 0; j < CHORD_SEGS - 1; j++) {
        if (side > 0) {
          addTri(lowerGrid[i][j], lowerGrid[i][j + 1], lowerGrid[i + 1][j]);
          addTri(lowerGrid[i + 1][j], lowerGrid[i][j + 1], lowerGrid[i + 1][j + 1]);
        } else {
          addTri(lowerGrid[i][j], lowerGrid[i + 1][j], lowerGrid[i][j + 1]);
          addTri(lowerGrid[i + 1][j], lowerGrid[i + 1][j + 1], lowerGrid[i][j + 1]);
        }
      }
    }
    accumulateNormals(indexOffsetLower);
  }

  buildWing(-1.0);
  buildWing(1.0);

  // =========================================================================
  // 4. NORMALIZE NORMALS & PACK INTERLEAVED FLOAT32ARRAY
  // =========================================================================
  var vertexCount = positions.length / 3;
  var vertices = new Float32Array(vertexCount * FLOATS_PER_VERTEX);
  var v, nx, ny, nz, len, base;

  for (v = 0; v < vertexCount; v++) {
    nx = normals[v * 3];
    ny = normals[v * 3 + 1];
    nz = normals[v * 3 + 2];
    len = Math.sqrt(nx * nx + ny * ny + nz * nz);
    if (len > 1e-8) {
      nx /= len;
      ny /= len;
      nz /= len;
    } else {
      nx = 0.0;
      ny = 1.0;
      nz = 0.0;
    }

    base = v * FLOATS_PER_VERTEX;
    vertices[base]     = positions[v * 3];
    vertices[base + 1] = positions[v * 3 + 1];
    vertices[base + 2] = positions[v * 3 + 2];
    vertices[base + 3] = nx;
    vertices[base + 4] = ny;
    vertices[base + 5] = nz;
    vertices[base + 6] = sides[v];
    vertices[base + 7] = spanUs[v];
    vertices[base + 8] = partIds[v];
  }

  var indexArray = new Uint16Array(indices);
  return {
    vertices: vertices,
    indices: indexArray,
    indexCount: indexArray.length
  };
}

/**
 * 3D Diagonal Migration Flock Simulation (ES5-compatible)
 *
 * Exports / top-level globals:
 *   - mulberry32(seed)
 *   - createFlock3D(seed)
 *   - updateBirdMatrix(bird, t, outMat4, outAnimVec4, outDepthOut)
 */

function imul32(a, b) {
    var ah = (a >>> 16) & 0xffff;
    var al = a & 0xffff;
    var bh = (b >>> 16) & 0xffff;
    var bl = b & 0xffff;
    return ((al * bl) + (((ah * bl + al * bh) << 16) >>> 0)) | 0;
}

function mulberry32(seed) {
    var a = (seed >>> 0) || 1;
    return function () {
        a |= 0;
        a = (a + 0x6D2B79F5) | 0;
        var t = imul32(a ^ (a >>> 15), 1 | a);
        t = (t + imul32(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
}

function evalBirdPath(bird, u, outPos) {
    // Full-screen 3D diagonal migration spine (right-handed: +X is screen-left, -X is screen-right):
    // Near lower-left (+10.5, -4.8, z~7.5) -> far upper-right (-31.5, +15.7, z~44)
    var sx = 10.5 - 42.0 * u + 2.8 * Math.sin(u * Math.PI * 1.2);
    var sy = -4.8 + 20.5 * u + 2.4 * Math.sin(u * Math.PI);
    var sz = 7.5 + 36.5 * u;

    // Gentle organic thermal weaving
    var wx = bird.ampX * Math.sin(u * bird.freqX + bird.phaseX);
    var wy = bird.ampY * Math.sin(u * bird.freqY + bird.phaseY);
    var wz = bird.ampZ * Math.sin(u * bird.freqZ + bird.phaseZ);

    // Perspective-cone lateral & vertical spread so birds fill left, top, bottom, and right
    var cone = 0.55 + 1.65 * u;

    outPos[0] = sx + bird.offsetX * cone + wx;
    outPos[1] = sy + bird.offsetY * cone + wy;
    outPos[2] = sz + bird.offsetZ + wz;
}

function createFlock3D(seed) {
    var rng = mulberry32(seed === undefined ? 1337 : seed);
    var count = 68;
    var birds = new Array(count);
    var p0 = [0, 0, 0];
    var p1 = [0, 0, 0];

    for (var i = 0; i < count; i++) {
        // Stratified u0 so the diagonal stream is continuously populated across [0, 1]
        var u0 = (i + rng() * 0.85) / count;

        // 3 interwoven ribbons: 0 = foreground low pass, 1 = main diagonal stream, 2 = high upper-sky arc
        var ribbon = i % 3;
        var offsetX, offsetY;
        if (ribbon === 0) {
            offsetX = (rng() * 2.0 - 1.0) * 6.5;
            offsetY = -2.8 + (rng() - 0.5) * 2.6;
        } else if (ribbon === 1) {
            offsetX = (rng() * 2.0 - 1.0) * 8.2;
            offsetY = (rng() * 2.0 - 1.0) * 3.4;
        } else {
            offsetX = (rng() * 2.0 - 1.0) * 7.5;
            offsetY = 2.6 + (rng() - 0.5) * 2.8;
        }

        var fanY = 0;
        var offsetZ = -1.6 + rng() * 7.2;

        // Low-frequency thermal weave
        var ampX = 0.35 + rng() * 0.65;
        var ampY = 0.25 + rng() * 0.55;
        var ampZ = 0.20 + rng() * 0.55;
        var freqX = 1.6 + rng() * 1.5;
        var freqY = 1.6 + rng() * 1.5;
        var freqZ = 1.4 + rng() * 1.3;
        var phaseX = rng() * Math.PI * 2.0;
        var phaseY = rng() * Math.PI * 2.0;
        var phaseZ = rng() * Math.PI * 2.0;

        var uSpeed = 0.068 + rng() * 0.026; // ~10.6 to 14.7 seconds per full-sky traversal
        var scale = 0.95 + rng() * 0.68;

        var bird = {
            id: i,
            u0: u0,
            uSpeed: uSpeed,
            scale: scale,
            offsetX: offsetX,
            offsetY: offsetY,
            offsetZ: offsetZ,
            fanY: fanY,
            ampX: ampX,
            ampY: ampY,
            ampZ: ampZ,
            freqX: freqX,
            freqY: freqY,
            freqZ: freqZ,
            phaseX: phaseX,
            phaseY: phaseY,
            phaseZ: phaseZ,
            wingPhase: rng() * Math.PI * 2.0,
            glidePeriod: 9.0 + rng() * 5.0, // 9-14s seamless thermal glides
            glideOffset: rng() * Math.PI * 2.0,
            rollBias: (rng() - 0.5) * 0.08,
            rollFreq: 0.35 + rng() * 0.35,
            rollPhase: rng() * Math.PI * 2.0,
            strokeAmp: 0.58,
            meanSpeed: 4.0,
            omega: 12.5
        };

        // Integrate arc length over 16 segments to couple Strouhal frequency (St = 0.28)
        var arcLen = 0.0;
        var steps = 16;
        evalBirdPath(bird, 0.0, p0);
        for (var s = 1; s <= steps; s++) {
            evalBirdPath(bird, s / steps, p1);
            var dx = p1[0] - p0[0];
            var dy = p1[1] - p0[1];
            var dz = p1[2] - p0[2];
            arcLen += Math.sqrt(dx * dx + dy * dy + dz * dz);
            p0[0] = p1[0];
            p0[1] = p1[1];
            p0[2] = p1[2];
        }

        bird.meanSpeed = arcLen * bird.uSpeed;
        // Choose strokeAmp so St = 0.28 yields ~1.8-2.5 Hz wingbeat
        var targetFreq = 1.85 + rng() * 0.60;
        bird.strokeAmp = (0.28 * bird.meanSpeed) / targetFreq;
        bird.omega = 2.0 * Math.PI * ((0.28 * bird.meanSpeed) / bird.strokeAmp);

        birds[i] = bird;
    }

    return birds;
}

// Reusable scratch buffers to avoid per-frame allocations
var _pPrev = [0, 0, 0];
var _pCurr = [0, 0, 0];
var _pNext = [0, 0, 0];

function updateBirdMatrix(bird, t, outMat4, outAnimVec4, outDepthOut) {
    // Wrap u seamlessly into [0, 1)
    var rawU = bird.u0 + bird.uSpeed * t;
    var u = rawU - Math.floor(rawU);

    // Smooth fade-in / fade-out at ends so birds never pop
    var birdAlpha = 1.0;
    if (u < 0.08) {
        var aIn = u / 0.08;
        birdAlpha = aIn * aIn * (3.0 - 2.0 * aIn);
    } else if (u > 0.92) {
        var aOut = (1.0 - u) / 0.08;
        birdAlpha = aOut * aOut * (3.0 - 2.0 * aOut);
    }

    // Evaluate position and exact central-difference velocity V = P(u + du) - P(u - du)
    var du = 0.002;
    evalBirdPath(bird, u - du, _pPrev);
    evalBirdPath(bird, u, _pCurr);
    evalBirdPath(bird, u + du, _pNext);

    var vx = _pNext[0] - _pPrev[0];
    var vy = _pNext[1] - _pPrev[1];
    var vz = _pNext[2] - _pPrev[2];
    var vLen = Math.sqrt(vx * vx + vy * vy + vz * vz) || 1.0;

    // Forward basis vector F (maps local +Z beak strictly along F)
    var fx = vx / vLen;
    var fy = vy / vLen;
    var fz = vz / vLen;

    // Right basis vector R = normalize(cross(worldUp(0,1,0), F))
    // For F = (0,0,1), cross((0,1,0), (0,0,1)) = (1,0,0) -> +X is right wing, det(R, U, F) = +1
    var rx0 = fz;
    var ry0 = 0.0;
    var rz0 = -fx;
    var rLen = Math.sqrt(rx0 * rx0 + ry0 * ry0 + rz0 * rz0);
    if (rLen < 1e-6) {
        rx0 = 1.0;
        ry0 = 0.0;
        rz0 = 0.0;
    } else {
        rx0 /= rLen;
        ry0 /= rLen;
        rz0 /= rLen;
    }

    // Dorsal up basis vector U = normalize(cross(F, R))
    var ux0 = fy * rz0 - fz * ry0;
    var uy0 = fz * rx0 - fx * rz0;
    var uz0 = fx * ry0 - fy * rx0;
    var uLen = Math.sqrt(ux0 * ux0 + uy0 * uy0 + uz0 * uz0) || 1.0;
    ux0 /= uLen;
    uy0 /= uLen;
    uz0 /= uLen;

    // Smooth banking roll around F from lateral path curvature + gentle glide sway
    var invDu2 = 1.0 / (du * du);
    var ax = (_pNext[0] - 2.0 * _pCurr[0] + _pPrev[0]) * invDu2;
    var ay = (_pNext[1] - 2.0 * _pCurr[1] + _pPrev[1]) * invDu2;
    var az = (_pNext[2] - 2.0 * _pCurr[2] + _pPrev[2]) * invDu2;
    var lateralAcc = ax * rx0 + ay * ry0 + az * rz0;
    var bankFromTurn = -lateralAcc * 0.012;
    if (bankFromTurn > 0.42) bankFromTurn = 0.42;
    if (bankFromTurn < -0.42) bankFromTurn = -0.42;

    var roll = bankFromTurn + bird.rollBias + 0.06 * Math.sin(t * bird.rollFreq + bird.rollPhase);
    var cosR = Math.cos(roll);
    var sinR = Math.sin(roll);

    var rx = rx0 * cosR + ux0 * sinR;
    var ry = ry0 * cosR + uy0 * sinR;
    var rz = rz0 * cosR + uz0 * sinR;

    var ux = -rx0 * sinR + ux0 * cosR;
    var uy = -ry0 * sinR + uy0 * cosR;
    var uz = -rz0 * sinR + uz0 * cosR;

    // Strouhal-coupled wingbeat (St = 0.28) with 55/45 asymmetric stroke & thermal glides
    var theta = bird.omega * t + bird.wingPhase;
    var skewed = theta + 0.14 * Math.sin(theta);

    var glidePhase = (2.0 * Math.PI * t) / bird.glidePeriod + bird.glideOffset;
    var glideAmp = 0.625 + 0.375 * Math.cos(glidePhase); // smooth in [0.25, 1.0]

    var bodyHeave = -0.045 * bird.scale * glideAmp * Math.sin(skewed);

    var px = _pCurr[0] + ux * bodyHeave;
    var py = _pCurr[1] + uy * bodyHeave;
    var pz = _pCurr[2] + uz * bodyHeave;

    // Write column-major 4x4 matrix into outMat4
    var s = bird.scale;
    outMat4[0] = rx * s;
    outMat4[1] = ry * s;
    outMat4[2] = rz * s;
    outMat4[3] = 0.0;

    outMat4[4] = ux * s;
    outMat4[5] = uy * s;
    outMat4[6] = uz * s;
    outMat4[7] = 0.0;

    outMat4[8] = fx * s;
    outMat4[9] = fy * s;
    outMat4[10] = fz * s;
    outMat4[11] = 0.0;

    outMat4[12] = px;
    outMat4[13] = py;
    outMat4[14] = pz;
    outMat4[15] = 1.0;

    // Write animation & depth outputs
    outAnimVec4[0] = skewed;
    outAnimVec4[1] = glideAmp;
    outAnimVec4[2] = bodyHeave;
    outAnimVec4[3] = birdAlpha;

    outDepthOut[0] = pz;
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        mulberry32: mulberry32,
        createFlock3D: createFlock3D,
        updateBirdMatrix: updateBirdMatrix
    };
}

function createBirdPass(gl, geom) {
    var VS_SOURCE = [
        'attribute vec3 a_pos;',
        'attribute vec3 a_norm;',
        'attribute float a_side;',
        'attribute float a_spanU;',
        'attribute float a_partId;',
        '',
        'uniform mat4 u_proj;',
        'uniform mat4 u_view;',
        'uniform mat4 u_model;',
        'uniform vec4 u_anim;',
        '',
        'varying vec3 v_norm;',
        'varying float v_depth;',
        '',
        'void main() {',
        '    vec3 pos = a_pos;',
        '    vec3 norm = a_norm;',
        '',
        '    if (a_partId > 0.5 && a_partId < 1.5) {',
        '        float span = max(a_spanU, 0.0001);',
        '        float p = u_anim.x - a_spanU * 1.15;',
        '        float s = sin(p);',
        '        float c = cos(p);',
        '',
        '        // Smooth upstroke elbow/wrist folding',
        '        float fold = max(0.0, s) * 0.28 * a_spanU * u_anim.y;',
        '        pos.x *= (1.0 - fold);',
        '        pos.z -= fold * 0.22;',
        '',
        '        // Smooth flexible vertical arc',
        '        float flapY = s * (0.52 * pow(span, 1.35)) * u_anim.y + 0.08 * a_spanU * (1.0 - u_anim.y);',
        '        pos.y += flapY;',
        '',
        '        // Subtle spanwise aerodynamic twist',
        '        float twist = c * 0.16 * a_spanU * u_anim.y;',
        '        float ct = cos(twist);',
        '        float st = sin(twist);',
        '        float ty = pos.y * ct - pos.z * st;',
        '        float tz = pos.y * st + pos.z * ct;',
        '        pos.y = ty;',
        '        pos.z = tz;',
        '',
        '        float nty = norm.y * ct - norm.z * st;',
        '        float ntz = norm.y * st + norm.z * ct;',
        '        norm.y = nty;',
        '        norm.z = ntz;',
        '',
        '        // Rotate surface normal for spanwise vertical bending',
        '        float bendSlope = s * 0.70 * pow(span, 0.35) * u_anim.y * a_side;',
        '        float bendAngle = atan(bendSlope);',
        '        float cb = cos(bendAngle);',
        '        float sb = sin(bendAngle);',
        '        float nbx = norm.x * cb - norm.y * sb;',
        '        float nby = norm.x * sb + norm.y * cb;',
        '        norm.x = nbx;',
        '        norm.y = nby;',
        '    }',
        '',
        '    pos.y += u_anim.z;',
        '',
        '    vec4 worldPos = u_model * vec4(pos, 1.0);',
        '    vec4 viewPos = u_view * worldPos;',
        '    gl_Position = u_proj * viewPos;',
        '',
        '    v_norm = normalize((u_model * vec4(norm, 0.0)).xyz);',
        '    v_depth = -viewPos.z;',
        '}'
    ].join('\n');

    var FS_SOURCE = [
        'precision highp float;',
        '',
        'uniform vec4 u_anim;',
        '',
        'varying vec3 v_norm;',
        'varying float v_depth;',
        '',
        'void main() {',
        '    vec3 n = normalize(v_norm);',
        '    vec3 sunDir = normalize(vec3(-0.55, 0.78, 0.35));',
        '    float ndl = max(dot(n, sunDir), 0.0);',
        '    float skyBounce = 0.26 * (0.5 + 0.5 * n.y);',
        '',
        '    float lum = 0.12 + 0.40 * ndl + skyBounce;',
        '    float fog = smoothstep(26.0, 64.0, v_depth) * 0.78;',
        '    lum = mix(lum, 1.0, fog);',
        '    lum = mix(1.0, lum, clamp(u_anim.w, 0.0, 1.0));',
        '',
        '    gl_FragColor = vec4(lum, lum, lum, 1.0);',
        '}'
    ].join('\n');

    function compileShader(type, src) {
        var shader = gl.createShader(type);
        gl.shaderSource(shader, src);
        gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
            var info = gl.getShaderInfoLog(shader);
            gl.deleteShader(shader);
            throw new Error('Bird shader compile error: ' + info);
        }
        return shader;
    }

    function createProgram(vsSrc, fsSrc) {
        var vs = compileShader(gl.VERTEX_SHADER, vsSrc);
        var fs = compileShader(gl.FRAGMENT_SHADER, fsSrc);
        var prog = gl.createProgram();
        gl.attachShader(prog, vs);
        gl.attachShader(prog, fs);
        gl.linkProgram(prog);
        if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
            var info = gl.getProgramInfoLog(prog);
            gl.deleteProgram(prog);
            throw new Error('Bird program link error: ' + info);
        }
        gl.deleteShader(vs);
        gl.deleteShader(fs);
        return prog;
    }

    var program = createProgram(VS_SOURCE, FS_SOURCE);

    var aPos = gl.getAttribLocation(program, 'a_pos');
    var aNorm = gl.getAttribLocation(program, 'a_norm');
    var aSide = gl.getAttribLocation(program, 'a_side');
    var aSpanU = gl.getAttribLocation(program, 'a_spanU');
    var aPartId = gl.getAttribLocation(program, 'a_partId');

    var uProj = gl.getUniformLocation(program, 'u_proj');
    var uView = gl.getUniformLocation(program, 'u_view');
    var uModel = gl.getUniformLocation(program, 'u_model');
    var uAnim = gl.getUniformLocation(program, 'u_anim');

    var vbo = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
    gl.bufferData(gl.ARRAY_BUFFER, geom.vertices, gl.STATIC_DRAW);

    var ibo = gl.createBuffer();
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, geom.indices, gl.STATIC_DRAW);

    var indexCount = geom.indexCount;
    var STRIDE = 9 * 4;

    var fbo = gl.createFramebuffer();
    var colorTex = gl.createTexture();
    var depthRbo = gl.createRenderbuffer();
    var width = 0;
    var height = 0;

    // Pre-allocated buffers for zero per-frame JS allocations
    var modelMat = new Float32Array(16);
    var animVec = new Float32Array(4);

    function resize(w, h) {
        var nw = w > 1 ? (w | 0) : 1;
        var nh = h > 1 ? (h | 0) : 1;
        if (nw === width && nh === height) {
            return;
        }
        width = nw;
        height = nh;

        gl.bindTexture(gl.TEXTURE_2D, colorTex);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);

        gl.bindRenderbuffer(gl.RENDERBUFFER, depthRbo);
        gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, width, height);

        gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, colorTex, 0);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depthRbo);

        gl.bindTexture(gl.TEXTURE_2D, null);
        gl.bindRenderbuffer(gl.RENDERBUFFER, null);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    }

    function render(birds, t, updateBirdMatrix, projMat, viewMat) {
        if (width === 0 || height === 0) {
            return;
        }

        gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
        gl.viewport(0, 0, width, height);

        gl.enable(gl.DEPTH_TEST);
        gl.depthFunc(gl.LEQUAL);
        gl.disable(gl.BLEND);

        gl.clearColor(1.0, 1.0, 1.0, 1.0);
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

        gl.useProgram(program);

        gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo);

        if (aPos >= 0) {
            gl.enableVertexAttribArray(aPos);
            gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, STRIDE, 0);
        }
        if (aNorm >= 0) {
            gl.enableVertexAttribArray(aNorm);
            gl.vertexAttribPointer(aNorm, 3, gl.FLOAT, false, STRIDE, 12);
        }
        if (aSide >= 0) {
            gl.enableVertexAttribArray(aSide);
            gl.vertexAttribPointer(aSide, 1, gl.FLOAT, false, STRIDE, 24);
        }
        if (aSpanU >= 0) {
            gl.enableVertexAttribArray(aSpanU);
            gl.vertexAttribPointer(aSpanU, 1, gl.FLOAT, false, STRIDE, 28);
        }
        if (aPartId >= 0) {
            gl.enableVertexAttribArray(aPartId);
            gl.vertexAttribPointer(aPartId, 1, gl.FLOAT, false, STRIDE, 32);
        }

        gl.uniformMatrix4fv(uProj, false, projMat);
        gl.uniformMatrix4fv(uView, false, viewMat);

        var i;
        var len = birds.length;
        var bird;
        var depthOut = [0.0];
        for (i = 0; i < len; i++) {
            bird = birds[i];
            updateBirdMatrix(bird, t, modelMat, animVec, depthOut);
            if (animVec[3] <= 0.001) {
                continue;
            }

            gl.uniformMatrix4fv(uModel, false, modelMat);
            gl.uniform4fv(uAnim, animVec);
            gl.drawElements(gl.TRIANGLES, indexCount, gl.UNSIGNED_SHORT, 0);
        }

        if (aNorm >= 0) gl.disableVertexAttribArray(aNorm);
        if (aSide >= 0) gl.disableVertexAttribArray(aSide);
        if (aSpanU >= 0) gl.disableVertexAttribArray(aSpanU);
        if (aPartId >= 0) gl.disableVertexAttribArray(aPartId);

        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    }

    function getTexture() {
        return colorTex;
    }

    return {
        resize: resize,
        render: render,
        getTexture: getTexture
    };
}

/**
 * Pass 2 GPU post-processing: 32-degree rotated circular AM halftone screen
 * (#161918 ink on #f5f2ec archival paper) + WebGL matrix helpers.
 * Plain ES5-compatible JS.
 */

function createPostPass(gl) {
  var vsSource = [
    "attribute vec2 a_pos;",
    "varying vec2 v_uv;",
    "void main() {",
    "  v_uv = a_pos * 0.5 + 0.5;",
    "  gl_Position = vec4(a_pos, 0.0, 1.0);",
    "}"
  ].join("\n");

  var fsSource = [
    "precision highp float;",
    "uniform sampler2D u_tex;",
    "uniform vec2 u_res;",
    "uniform float u_cell;",
    "uniform float u_aa;",
    "varying vec2 v_uv;",
    "",
    "void main() {",
    "  vec3 src = texture2D(u_tex, v_uv).rgb;",
    "  float lum = dot(src, vec3(0.299, 0.587, 0.114));",
    "  float darkness = clamp(1.0 - lum, 0.0, 1.0);",
    "",
    "  vec2 px = v_uv * u_res;",
    "  // 32 degree screen rotation: cos(32 deg) = 0.8480481, sin(32 deg) = 0.5299193",
    "  float c = 0.8480481;",
    "  float s = 0.5299193;",
    "  vec2 rot = vec2(c * px.x - s * px.y, s * px.x + c * px.y);",
    "",
    "  vec2 cellPos = fract(rot / u_cell) - 0.5;",
    "  float dist = length(cellPos) * u_cell;",
    "  float radius = sqrt(darkness) * 0.72 * u_cell;",
    "  float aa = max(u_aa, 0.001);",
    "  float inkCov = smoothstep(radius + aa, radius - aa, dist) * smoothstep(0.0, 0.015, darkness);",
    "",
    "  // Whisper-fine archival paper tooth",
    "  float grain = fract(sin(dot(floor(px), vec2(12.9898, 78.233))) * 43758.5453);",
    "  vec3 paper = vec3(0.9608, 0.9490, 0.9255) + (grain - 0.5) * 0.006;",
    "  vec3 ink = vec3(0.0863, 0.0980, 0.0941);",
    "",
    "  gl_FragColor = vec4(mix(paper, ink, inkCov), 1.0);",
    "}"
  ].join("\n");

  function compileShader(type, source) {
    var shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
      var err = gl.getShaderInfoLog(shader);
      gl.deleteShader(shader);
      throw new Error("PostPass shader compile error: " + err);
    }
    return shader;
  }

  var vs = compileShader(gl.VERTEX_SHADER, vsSource);
  var fs = compileShader(gl.FRAGMENT_SHADER, fsSource);
  var program = gl.createProgram();
  gl.attachShader(program, vs);
  gl.attachShader(program, fs);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    var err = gl.getProgramInfoLog(program);
    gl.deleteProgram(program);
    throw new Error("PostPass program link error: " + err);
  }
  gl.deleteShader(vs);
  gl.deleteShader(fs);

  var aPosLoc = gl.getAttribLocation(program, "a_pos");
  var uTexLoc = gl.getUniformLocation(program, "u_tex");
  var uResLoc = gl.getUniformLocation(program, "u_res");
  var uCellLoc = gl.getUniformLocation(program, "u_cell");
  var uAaLoc = gl.getUniformLocation(program, "u_aa");

  var quadVbo = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, quadVbo);
  gl.bufferData(
    gl.ARRAY_BUFFER,
    new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
    gl.STATIC_DRAW
  );

  return {
    render: function (fboTex, width, height, cellSizePx, aaPx) {
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, width, height);
      gl.disable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);

      gl.useProgram(program);

      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, fboTex);
      gl.uniform1i(uTexLoc, 0);
      gl.uniform2f(uResLoc, width, height);
      gl.uniform1f(uCellLoc, cellSizePx > 0 ? cellSizePx : 6.0);
      gl.uniform1f(uAaLoc, aaPx !== undefined ? aaPx : 0.85);

      gl.bindBuffer(gl.ARRAY_BUFFER, quadVbo);
      gl.enableVertexAttribArray(aPosLoc);
      gl.vertexAttribPointer(aPosLoc, 2, gl.FLOAT, false, 0, 0);

      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
  };
}

function createPerspectiveMat(fovDeg, aspect, near, far, out) {
  if (!out) {
    out = new Float32Array(16);
  }
  var f = 1.0 / Math.tan((fovDeg * Math.PI / 180.0) * 0.5);
  var nf = 1.0 / (near - far);

  out[0] = f / aspect;
  out[1] = 0;
  out[2] = 0;
  out[3] = 0;

  out[4] = 0;
  out[5] = f;
  out[6] = 0;
  out[7] = 0;

  out[8] = 0;
  out[9] = 0;
  out[10] = (far + near) * nf;
  out[11] = -1;

  out[12] = 0;
  out[13] = 0;
  out[14] = (2.0 * far * near) * nf;
  out[15] = 0;

  return out;
}

function createLookAtMat(eye, target, up, out) {
  if (!out) {
    out = new Float32Array(16);
  }
  var zx = eye[0] - target[0];
  var zy = eye[1] - target[1];
  var zz = eye[2] - target[2];
  var zLen = Math.sqrt(zx * zx + zy * zy + zz * zz);
  if (zLen > 0.000001) {
    zx /= zLen;
    zy /= zLen;
    zz /= zLen;
  } else {
    zz = 1;
  }

  var xx = up[1] * zz - up[2] * zy;
  var xy = up[2] * zx - up[0] * zz;
  var xz = up[0] * zy - up[1] * zx;
  var xLen = Math.sqrt(xx * xx + xy * xy + xz * xz);
  if (xLen > 0.000001) {
    xx /= xLen;
    xy /= xLen;
    xz /= xLen;
  } else {
    xx = 0;
    xy = 0;
    xz = 0;
  }

  var yx = zy * xz - zz * xy;
  var yy = zz * xx - zx * xz;
  var yz = zx * xy - zy * xx;
  var yLen = Math.sqrt(yx * yx + yy * yy + yz * yz);
  if (yLen > 0.000001) {
    yx /= yLen;
    yy /= yLen;
    yz /= yLen;
  } else {
    yx = 0;
    yy = 0;
    yz = 0;
  }

  out[0] = xx;
  out[1] = yx;
  out[2] = zx;
  out[3] = 0;

  out[4] = xy;
  out[5] = yy;
  out[6] = zy;
  out[7] = 0;

  out[8] = xz;
  out[9] = yz;
  out[10] = zz;
  out[11] = 0;

  out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
  out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
  out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
  out[15] = 1;

  return out;
}

  var canvas = document.createElement('canvas');
  canvas.id = 'redwood-bg';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.prepend(canvas);

  var gl = canvas.getContext('webgl', { alpha: false, antialias: false, powerPreference: 'high-performance' }) ||
           canvas.getContext('experimental-webgl', { alpha: false, antialias: false });
  if (!gl) {
    var ctx2 = canvas.getContext('2d');
    if (ctx2) {
      ctx2.fillStyle = '#f5f2ec';
      ctx2.fillRect(0, 0, canvas.width, canvas.height);
    }
    return;
  }

  var geom = buildGullGeometry();
  var birds = createFlock3D(20261217);
  var birdPass = createBirdPass(gl, geom);
  var postPass = createPostPass(gl);

  var projMat = new Float32Array(16);
  var viewMat = new Float32Array(16);
  var eye = [0.0, -0.4, -2.5];
  var target = [0.0, 0.6, 16.0];
  var up = [0.0, 1.0, 0.0];

  var W = 0;
  var H = 0;
  var DPR = 1;
  var rafId = 0;
  var isHidden = document.hidden;
  var inApp = false;
  var hasSyncedApp = false;
  var lastSyncMs = -Infinity;
  var lastDrawMs = -Infinity;
  var lastResizeCheckMs = -Infinity;

  // Optional ?demo_t=<sec> QA hook
  var demoTime = null;
  var m = /[?&]demo_t=([0-9.]+)/.exec(window.location.search || '');
  if (m) {
    demoTime = parseFloat(m[1]);
  }

  function syncAppState(now) {
    var ts = typeof now === 'number' ? now : (window.performance ? performance.now() : Date.now());
    if (now !== undefined && hasSyncedApp && ts - lastSyncMs < 250) {
      return inApp;
    }
    lastSyncMs = ts;
    var shell = document.getElementById('app-shell');
    var nextInApp = !!(shell && !shell.classList.contains('hidden'));
    if (!hasSyncedApp || nextInApp !== inApp) {
      hasSyncedApp = true;
      inApp = nextInApp;
      if (inApp) {
        document.body.classList.add('redwood-in-app');
      } else {
        document.body.classList.remove('redwood-in-app');
      }
    }
    return inApp;
  }

  function resize() {
    DPR = Math.min(window.devicePixelRatio || 1, 1.25);
    W = window.innerWidth;
    H = window.innerHeight;
    canvas.width = Math.max(1, Math.round(W * DPR));
    canvas.height = Math.max(1, Math.round(H * DPR));
    canvas.style.width = W + 'px';
    canvas.style.height = H + 'px';

    var aspect = W / Math.max(H, 1);
    var fov = W < 640 ? 54.0 : 46.0;
    createPerspectiveMat(fov, aspect, 0.5, 120.0, projMat);
    createLookAtMat(eye, target, up, viewMat);
    birdPass.resize(canvas.width, canvas.height);

    if (demoTime !== null) {
      renderFrame(demoTime);
    }
  }

  function renderFrame(t, now) {
    syncAppState(now);
    birdPass.render(birds, t, updateBirdMatrix, projMat, viewMat);
    var cellPx = (W < 640 ? 2.6 : 3.2) * DPR;
    postPass.render(birdPass.getTexture(), canvas.width, canvas.height, cellPx, 0.72 * DPR);
  }

  function loop(now) {
    if (isHidden) {
      rafId = 0;
      return;
    }
    syncAppState(now);
    var minFrameMs = inApp ? 33 : 0;
    if (minFrameMs > 0 && now - lastDrawMs < minFrameMs) {
      rafId = requestAnimationFrame(loop);
      return;
    }
    if (now - lastResizeCheckMs >= 500) {
      lastResizeCheckMs = now;
      if (window.innerWidth !== W || window.innerHeight !== H) {
        resize();
      }
    }
    lastDrawMs = now;
    renderFrame(now * 0.001, now);
    rafId = requestAnimationFrame(loop);
  }

  resize();

  var rt = 0;
  window.addEventListener('resize', function () {
    clearTimeout(rt);
    rt = setTimeout(resize, 180);
  });

  document.addEventListener('visibilitychange', function () {
    isHidden = document.hidden;
    if (!isHidden && demoTime === null && !rafId) {
      rafId = requestAnimationFrame(loop);
    }
  });

  if (demoTime !== null) {
    renderFrame(demoTime);
  } else {
    rafId = requestAnimationFrame(loop);
  }

})();
