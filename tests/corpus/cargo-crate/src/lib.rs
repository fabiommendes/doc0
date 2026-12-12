//! Areas of simple shapes.

/// Area of a rectangle.
///
/// ```
/// assert_eq!(tiny_geometry::area(2, 3), 6);
/// ```
pub fn area(width: u32, height: u32) -> u32 {
    width * height
}
