//! Bounded ring buffer.

use std::collections::VecDeque;

/// Trait so we can size raw bytes vs. line strings differently if needed.
pub trait HasSize {
    fn size(&self) -> usize;
}

impl HasSize for bytes::Bytes {
    fn size(&self) -> usize {
        self.len()
    }
}

impl HasSize for String {
    fn size(&self) -> usize {
        self.len()
    }
}

/// FIFO ring bounded by total byte size (sum of `size()` over items).
pub struct ByteRing<T: HasSize> {
    inner: VecDeque<T>,
    current_bytes: usize,
    max_bytes: usize,
    max_items: usize,
}

impl<T: HasSize> ByteRing<T> {
    pub fn new(max_bytes: usize, max_items: usize) -> Self {
        Self {
            inner: VecDeque::with_capacity(64),
            current_bytes: 0,
            max_bytes,
            max_items,
        }
    }

    pub fn push(&mut self, item: T) {
        self.current_bytes += item.size();
        self.inner.push_back(item);
        while self.inner.len() > self.max_items || self.current_bytes > self.max_bytes {
            if let Some(dropped) = self.inner.pop_front() {
                self.current_bytes = self.current_bytes.saturating_sub(dropped.size());
            } else {
                break;
            }
        }
    }

    #[allow(dead_code)] // exposed for diagnostics / future inspection routes
    pub fn iter(&self) -> impl Iterator<Item = &T> {
        self.inner.iter()
    }

    pub fn last_n(&self, n: usize) -> Vec<&T> {
        let len = self.inner.len();
        let start = len.saturating_sub(n);
        self.inner.range(start..).collect()
    }

    pub fn len(&self) -> usize {
        self.inner.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn evicts_by_bytes() {
        let mut r: ByteRing<String> = ByteRing::new(10, 100);
        r.push("hello".into()); // 5
        r.push("world".into()); // 5 (total 10)
        assert_eq!(r.len(), 2);
        r.push("!".into()); // total 11 -> drops "hello"
        assert_eq!(r.len(), 2);
        assert_eq!(r.iter().next().unwrap(), "world");
    }

    #[test]
    fn evicts_by_count() {
        let mut r: ByteRing<String> = ByteRing::new(10_000, 2);
        r.push("a".into());
        r.push("b".into());
        r.push("c".into());
        assert_eq!(r.len(), 2);
        let collected: Vec<_> = r.iter().cloned().collect();
        assert_eq!(collected, vec!["b", "c"]);
    }

    #[test]
    fn last_n() {
        let mut r: ByteRing<String> = ByteRing::new(10_000, 100);
        for i in 0..10 {
            r.push(format!("line {i}"));
        }
        let last3: Vec<_> = r.last_n(3).into_iter().cloned().collect();
        assert_eq!(last3, vec!["line 7", "line 8", "line 9"]);
    }
}
