"""Built-in sources that prove an installed grammar still yields the recorded declarations.

A grammar release may rename or renest nodes, which would silently change what the readers in
``syntax_only`` find. The digest recorded per language in ``domain.extractors.SYNTAX_LANGUAGES`` is
part of its contract, and a worker that cannot reproduce it fails that language closed.
"""

from __future__ import annotations

from buildlens.domain.extractors import SYNTAX_LANGUAGES
from buildlens.domain.source import digest
from buildlens.infrastructure.structural import syntax_only

CANARY: dict[str, tuple[tuple[str, bytes], ...]] = {
    "Go": (
        (
            "canary.go",
            b"""package main
type S struct{ A int }
type I interface{ Do() int }
type ( A = int; B int )
func (s *S) Do() int { return 1 }
func (l List[T]) Len() int { return 1 }
func Map[T any](x T) T { return x }
func broken( {
""",
        ),
    ),
    "Rust": (
        (
            "canary.rs",
            b"""pub struct A { x: i32 }
pub enum E { X }
union U { a: i32 }
type T = i32;
pub trait Tr { fn need(&self); fn has(&self) {} }
impl<T> Tr for Vec<T> { fn need(&self) {} }
impl crate::a::A { pub async fn new() {} fn bad() { let x = ; } }
mod m { fn inner() { fn deep() {} } }
mod outer;
macro_rules! mm { () => {} }
extern "C" { fn ext(); }
""",
        ),
    ),
    "Java": (
        (
            "Canary.java",
            b"""package a.b;
@Deprecated
public class Foo<T> extends Bar {
  Foo() {}
  Runnable r = new Runnable() { public void run() {} };
  int x() { return 1; }
  int bad() { return (; }
  enum E { A; void q() {} }
}
interface I { int a(); }
record R(int a) { R { } }
@interface An { int v(); }
""",
        ),
    ),
    "C": (
        (
            "canary.h",
            b"""#ifndef A_H
#define A_H
#ifdef __cplusplus
extern "C" {
#endif
struct s { int a; };
struct fwd;
typedef struct { int b; } t;
typedef int (*cb)(int);
enum e { X };
int f(void);
int (*pointer)(void);
static inline int *g(int a) { return 0; }
#define MAX(a, b) ((a) > (b) ? (a) : (b))
extern int v;
#ifdef __cplusplus
}
#endif
#endif
""",
        ),
        ("canary-cpp.h", b"namespace n { class C { public: int m(); }; }\n"),
        ("canary.c", b"int main(void) { return 0; }\nint bad(void) { return (; }\n"),
    ),
    "C++": (
        (
            "canary.cpp",
            b"""namespace a::b {
class H { public: H(); ~H(); int m() const; bool operator==(int) const; operator bool(); };
}
template <typename T> struct TT { T v; };
template <typename T> T id(T x) { return x; }
int a::b::H::m() const { return 1; }
using Al = int;
enum class Ec { A };
extern "C" { void c1(); }
namespace { int anon() { return 0; } }
""",
        ),
    ),
    "C#": (
        (
            "canary.cs",
            b"""namespace N.M;
public class C : D {
  public C() {}
  async Task M() { int L() => 1; }
  int P { get; set; }
  struct Q {}
  int Bad() { return (; }
}
interface I { void A(); }
enum E { A }
record R(int X);
delegate int Dg(int x);
""",
        ),
        ("canary-block.cs", b"namespace N.M { class C { void M() {} } }\n"),
    ),
    "Ruby": (
        (
            "canary.rb",
            b"""module M
  class R < B
    def go; 1; end
    private def hidden; end
    def self.make; end
    class << self
      def x; end
    end
  end
end
class A::B; end
def top; end
""",
        ),
    ),
    "PHP": (
        (
            "canary.php",
            b"""<?php
namespace App\\X;
interface I { function a(); }
trait T { function t() {} }
enum E: string { case A = 'a'; function q() {} }
abstract class P extends Q { public function m() { return 1; } function bad() { return (; } }
if (!function_exists('f')) { function f() { return function () {}; } }
""",
        ),
        ("canary-block.php", b"<?php\nnamespace A { class B {} }\n"),
    ),
    "SQL": (
        (
            "canary.sql",
            b"""CREATE TABLE public.users (id int primary key);
CREATE OR REPLACE VIEW v AS SELECT 1;
CREATE MATERIALIZED VIEW mv AS SELECT 1;
CREATE FUNCTION add(a int, b int) RETURNS int AS $$ SELECT a + b; $$ LANGUAGE sql;
CREATE TYPE mood AS ENUM ('a','b');
CREATE INDEX ix ON users (id);
CREATE SCHEMA s;
SELECT * FROM users;
""",
        ),
    ),
    "Shell": (
        (
            "canary.sh",
            b"""#!/bin/bash
deploy() { echo hi; }
function other { inner() { :; }; }
deploy
""",
        ),
    ),
}


def canary_digest(language: str) -> str:
    """Everything the pass stores for the built-in sources, except random identifiers."""
    values: list[object] = []
    for locator, data in CANARY[language]:
        result = syntax_only.extract(language, locator, data)
        names = {item.id: item.qualified_name for item in result.symbols}
        values.append(
            [
                locator,
                result.extraction.outcome,
                result.extraction.artifact_facts,
                [
                    [
                        item.kind,
                        item.declaration_form,
                        item.qualified_name,
                        names.get(item.parent_id) if item.parent_id else None,
                        item.is_async,
                        item.start_offset,
                        item.end_offset,
                    ]
                    for item in result.symbols
                ],
            ]
        )
    return digest(values)


def verify_canary(language: str) -> str | None:
    """``None`` when the installed grammars reproduce the recorded canary, else an error code."""
    try:
        for grammar in {SYNTAX_LANGUAGES[language].slug, *({"cpp"} if language == "C" else ())}:
            syntax_only.load(grammar)
        value = canary_digest(language)
    except syntax_only.GrammarUnavailableError as error:
        return str(error)
    except Exception:
        return "LANGUAGE_UNAVAILABLE"
    return None if value == SYNTAX_LANGUAGES[language].canary else "GRAMMAR_CANARY_MISMATCH"
