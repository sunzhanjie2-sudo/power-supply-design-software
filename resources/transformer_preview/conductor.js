import * as THREE from 'three';

export function conductorGeometry(samples,sides) {
  const vertices = [], normals = [], indices = [];
  const point = i => new THREE.Vector3(...samples[i].point);
  for (let i = 0; i < samples.length; i++) {
    const sample = samples[i], center = point(i);
    const tangent = point(Math.min(samples.length - 1, i + 1))
      .sub(point(Math.max(0, i - 1))).normalize();
    let radial = new THREE.Vector3(...sample.normal);
    radial.addScaledVector(tangent, -radial.dot(tangent));
    if (radial.lengthSq() < 1e-10) {
      radial = new THREE.Vector3(Math.abs(tangent.x) < .8 ? 1 : 0, Math.abs(tangent.x) < .8 ? 0 : 1, 0);
      radial.addScaledVector(tangent, -radial.dot(tangent));
    }
    radial.normalize();
    const axial = new THREE.Vector3().crossVectors(tangent, radial).normalize();
    const r = Math.max(sample.height / 2, 1e-8), z = Math.max(sample.width / 2, 1e-8);
    for (let side = 0; side < sides; side++) {
      const angle = side / sides * 2 * Math.PI, c = Math.cos(angle), s = Math.sin(angle);
      const position = center.clone().addScaledVector(radial, r * c).addScaledVector(axial, z * s);
      const normal = radial.clone().multiplyScalar(c / r).addScaledVector(axial, s / z).normalize();
      vertices.push(...position.toArray());
      normals.push(...normal.toArray());
      if (i < samples.length - 1) {
        const a = i * sides + side, b = i * sides + (side + 1) % sides;
        indices.push(a, b, a + sides, b, b + sides, a + sides);
      }
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
  geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
  geometry.setIndex(indices);
  geometry.computeBoundingSphere();
  return geometry;
}
