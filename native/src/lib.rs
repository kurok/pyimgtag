//! Exact Hamming-distance grouping for one batch of 64-bit perceptual hashes.
#![forbid(unsafe_code)]

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

// One band at a time: at most 2^22 u32 heads (16 MiB). The input, parent
// and next arrays together use at most another 16 MiB.
const MAX_HASHES: usize = 1 << 20;
const END: u32 = u32::MAX;

#[pymodule]
fn pyimgtag_phash(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(group64_v1, module)?)
}

/// Return a representative index for each hash. Indices are local to this batch.
#[pyfunction]
fn group64_v1(
    py: Python<'_>,
    hashes: &Bound<'_, PyList>,
    threshold: u32,
    bands: usize,
) -> PyResult<Vec<u32>> {
    let count = hashes.len();
    if count > MAX_HASHES || !(3..=8).contains(&bands) || threshold / bands as u32 > 3 {
        return Err(PyValueError::new_err(
            "unsupported pHash batch or band plan",
        ));
    }
    // Generic sequence extraction can follow a list subclass's longer iterator.
    // Copy exactly the checked number of slots before releasing the GIL.
    let mut values = Vec::with_capacity(count);
    for i in 0..count {
        values.push(hashes.get_item(i)?.extract::<u64>()?);
    }
    Ok(py.detach(move || components(&values, threshold, bands)))
}

fn root(parent: &mut [u32], mut i: usize) -> usize {
    while parent[i] as usize != i {
        parent[i] = parent[parent[i] as usize];
        i = parent[i] as usize;
    }
    i
}

// Build every mask with at most radius bits set, including the exact bucket.
fn masks(width: usize, radius: u32) -> Vec<usize> {
    let mut result = vec![0usize];
    for bit in 0..width {
        for j in 0..result.len() {
            let mask = result[j];
            if mask.count_ones() < radius {
                result.push(mask | (1 << bit));
            }
        }
    }
    result
}

fn components(values: &[u64], threshold: u32, bands: usize) -> Vec<u32> {
    let mut parent: Vec<u32> = (0..values.len() as u32).collect();
    let mut next = vec![END; values.len()];
    let mut shift = 0;
    for band in 0..bands {
        // A matching pair must differ by at most floor(threshold / bands)
        // bits in at least one band. Verify the full hashes before linking.
        let width = 64 / bands + usize::from(band < 64 % bands);
        let flips = masks(width, threshold / bands as u32);
        let mut heads = vec![END; 1 << width];
        for (i, &value) in values.iter().enumerate() {
            let key = (value >> shift) as usize & (heads.len() - 1);
            for flip in &flips {
                let mut hit = heads[key ^ flip];
                while hit != END {
                    let j = hit as usize;
                    if (value ^ values[j]).count_ones() <= threshold {
                        let a = root(&mut parent, i);
                        let b = root(&mut parent, j);
                        parent[a] = b as u32;
                    }
                    hit = next[j];
                }
            }
            // All links read in this band refer to earlier, already overwritten entries.
            next[i] = heads[key];
            heads[key] = i as u32;
        }
        shift += width;
    }
    for i in 0..values.len() {
        parent[i] = root(&mut parent, i) as u32;
    }
    parent
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn uneven_bands_include_the_high_bit_and_verify_full_distance() {
        // Two changes in each of the first two bands, one in the last.
        let near = 3 | (3 << 22) | (1u64 << 63);
        let far = 0xff << 40;
        let ids = components(&[0, near, far], 5, 3);
        assert_eq!(ids[0], ids[1]);
        assert_ne!(ids[0], ids[2]);
    }

    #[test]
    fn probes_are_unique_and_cover_the_radius() {
        for radius in 0..=3 {
            let mut actual = masks(8, radius);
            actual.sort_unstable();
            let expected: Vec<_> = (0usize..256).filter(|m| m.count_ones() <= radius).collect();
            assert_eq!(actual, expected);
        }
    }
}
