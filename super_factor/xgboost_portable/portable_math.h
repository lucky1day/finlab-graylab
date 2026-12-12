/**
 * 超级因子平台补丁：与 CPU 架构和系统 libm 无关的 exp/log。
 *
 * 只用 IEEE 754 双精度四则运算及 floor/frexp/ldexp（精确运算），在以 -ffp-contract=off 编译时，
 * arm64（Apple libm）与 x86_64（glibc，含其 FMA 变体）上结果逐位相同。精度约 1e-16 相对误差，
 * 舍入到 float 后绝大多数情况下与正确舍入一致；要求的是两端一致，而不是与某一 libm 一致。
 */
#ifndef XGBOOST_COMMON_PORTABLE_MATH_H_
#define XGBOOST_COMMON_PORTABLE_MATH_H_

#include <cmath>
#include <cstdint>
#include <limits>
#include <utility>

namespace xgboost {
namespace common {

inline double PortableExp(double x) {
  if (std::isnan(x)) return x;
  if (x > 709.782712893384) return std::numeric_limits<double>::infinity();
  if (x < -708.0) return 0.0;  // 避开次正规数区间；本库调用处结果均在 float 范围内
  // fdlibm 的 ln2 高低位拆分：高位末 21 位为 0，k * kLn2Hi 对 |k| < 2^20 精确。
  constexpr double kLn2Hi = 6.93147180369123816490e-01;
  constexpr double kLn2Lo = 1.90821492927058770002e-10;
  constexpr double kInvLn2 = 1.44269504088896338700e+00;
  const double k = std::floor(x * kInvLn2 + 0.5);
  const double r = (x - k * kLn2Hi) - k * kLn2Lo;  // |r| <= ~0.347
  // exp(r) 的 Taylor 展开到 r^13（截断误差 < 5e-18），Horner 求值。
  double p = 1.0 / 6227020800.0;
  p = p * r + 1.0 / 479001600.0;
  p = p * r + 1.0 / 39916800.0;
  p = p * r + 1.0 / 3628800.0;
  p = p * r + 1.0 / 362880.0;
  p = p * r + 1.0 / 40320.0;
  p = p * r + 1.0 / 5040.0;
  p = p * r + 1.0 / 720.0;
  p = p * r + 1.0 / 120.0;
  p = p * r + 1.0 / 24.0;
  p = p * r + 1.0 / 6.0;
  p = p * r + 0.5;
  p = p * r + 1.0;
  p = p * r + 1.0;
  return std::ldexp(p, static_cast<int>(k));
}

inline double PortableLog(double x) {
  if (std::isnan(x) || x < 0.0) return std::numeric_limits<double>::quiet_NaN();
  if (x == 0.0) return -std::numeric_limits<double>::infinity();
  if (std::isinf(x)) return x;
  int e = 0;
  double m = std::frexp(x, &e);  // x = m * 2^e，m 属于 [0.5, 1)
  if (m < 0.70710678118654752440) {
    m *= 2.0;
    e -= 1;
  }
  // log(m) = 2 * atanh(s)，s = (m-1)/(m+1)，|s| <= 0.1716；级数到 s^25（截断误差 < 1e-19）。
  const double s = (m - 1.0) / (m + 1.0);
  const double s2 = s * s;
  double t = 1.0 / 25.0;
  t = t * s2 + 1.0 / 23.0;
  t = t * s2 + 1.0 / 21.0;
  t = t * s2 + 1.0 / 19.0;
  t = t * s2 + 1.0 / 17.0;
  t = t * s2 + 1.0 / 15.0;
  t = t * s2 + 1.0 / 13.0;
  t = t * s2 + 1.0 / 11.0;
  t = t * s2 + 1.0 / 9.0;
  t = t * s2 + 1.0 / 7.0;
  t = t * s2 + 1.0 / 5.0;
  t = t * s2 + 1.0 / 3.0;
  t = t * s2 + 1.0;
  constexpr double kLn2 = 6.93147180559945286227e-01;
  return 2.0 * s * t + static_cast<double>(e) * kLn2;
}

inline float PortableExpf(float x) { return static_cast<float>(PortableExp(static_cast<double>(x))); }
inline float PortableLogf(float x) { return static_cast<float>(PortableLog(static_cast<double>(x))); }

// 随机抽样：随机引擎（mt19937、linear_congruential_engine）的输出序列由 C++ 标准规定，两端相同；
// 但 std::bernoulli_distribution、std::shuffle 的算法由标准库自行实现（libc++ 与 libstdc++ 不同）。
// 以下只用引擎原始输出与确定性的整数/双精度运算。

class PortableBernoulli {
 public:
  explicit PortableBernoulli(double p) : p_{p} {}
  template <typename Engine>
  bool operator()(Engine& eng) const {
    const double span = static_cast<double>(static_cast<std::uint64_t>(Engine::max() - Engine::min()) + 1);
    return static_cast<double>(static_cast<std::uint64_t>(eng() - Engine::min())) / span < p_;
  }

 private:
  double p_;
};

template <typename Engine>
inline std::uint64_t PortableUniformIndex(Engine& eng, std::uint64_t range) {  // [0, range) 无偏，拒绝采样
  const std::uint64_t span = static_cast<std::uint64_t>(Engine::max() - Engine::min()) + 1;
  const std::uint64_t limit = span - span % range;
  std::uint64_t r = 0;
  do {
    r = static_cast<std::uint64_t>(eng() - Engine::min());
  } while (r >= limit);
  return r % range;
}

template <typename It, typename Engine>
inline void PortableShuffle(It first, It last, Engine& eng) {  // Fisher–Yates
  const auto n = static_cast<std::uint64_t>(last - first);
  for (std::uint64_t i = n; i > 1; --i) {
    const std::uint64_t j = PortableUniformIndex(eng, i);
    std::swap(first[i - 1], first[j]);
  }
}

}  // namespace common
}  // namespace xgboost

#endif  // XGBOOST_COMMON_PORTABLE_MATH_H_
