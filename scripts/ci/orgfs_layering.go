// Parse source supplied by the Python gate. Never build or run the scanned tree.
// Package bindings resolve constants across files. Local alternatives are joined
// so assigning a second operation does not erase the first one.
package main

import (
	"bytes"
	"encoding/json"
	"go/ast"
	"go/format"
	"go/parser"
	"go/token"
	"log"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

type bindings map[string][]ast.Expr
type site [4]string

func text(n ast.Node) string {
	var b bytes.Buffer
	if err := format.Node(&b, token.NewFileSet(), n); err != nil {
		log.Fatal(err)
	}
	return b.String()
}

func bind(env bindings, n ast.Node) {
	switch x := n.(type) {
	case *ast.ValueSpec:
		for i, name := range x.Names {
			if i < len(x.Values) {
				env[name.Name] = append(env[name.Name], x.Values[i])
			}
		}
	case *ast.AssignStmt:
		for i, lhs := range x.Lhs {
			if name, ok := lhs.(*ast.Ident); ok && i < len(x.Rhs) {
				env[name.Name] = append(env[name.Name], x.Rhs[i])
			}
		}
	}
}

func (env bindings) resolve(expr ast.Expr, depth int) []string {
	if depth > 12 {
		return nil
	}
	next := func(e ast.Expr) []string { return env.resolve(e, depth+1) }
	var out []string
	switch e := expr.(type) {
	case *ast.BasicLit:
		if e.Kind == token.STRING {
			s, err := strconv.Unquote(e.Value)
			if err != nil {
				log.Fatal(err)
			}
			return []string{s}
		}
	case *ast.Ident:
		for _, value := range env[e.Name] {
			out = append(out, next(value)...)
		}
	case *ast.ParenExpr:
		return next(e.X)
	case *ast.BinaryExpr:
		if e.Op == token.ADD {
			for _, a := range next(e.X) {
				for _, b := range next(e.Y) {
					out = append(out, a+b)
				}
			}
		}
	case *ast.CompositeLit:
		for _, elem := range e.Elts {
			if field, ok := elem.(*ast.KeyValueExpr); ok && text(field.Key) == "Op" {
				out = append(out, next(field.Value)...)
			}
		}
	}
	return out
}

func (env bindings) targets(expr ast.Expr, depth int) []string {
	if depth > 12 {
		return nil
	}
	next := func(e ast.Expr) []string { return env.targets(e, depth+1) }
	var out []string
	switch e := expr.(type) {
	case *ast.Ident:
		out = append(out, e.Name)
		for _, value := range env[e.Name] {
			out = append(out, next(value)...)
		}
	case *ast.SelectorExpr:
		return []string{e.Sel.Name}
	case *ast.IndexExpr:
		return next(e.X)
	case *ast.CompositeLit:
		for _, item := range e.Elts {
			out = append(out, next(item)...)
		}
	case *ast.KeyValueExpr:
		return next(e.Value)
	case *ast.ParenExpr:
		return next(e.X)
	}
	return out
}

func (env bindings) isOp(e ast.Expr) bool {
	for _, name := range env.targets(e, 0) {
		if name == "Op" || name == "op" {
			return true
		}
	}
	return false
}

func location(parents []ast.Node, node ast.Node) string {
	var parts []string
	for i, parent := range parents {
		switch p := parent.(type) {
		case *ast.IfStmt:
			if i+1 < len(parents) && parents[i+1] == p.Body {
				parts = append(parts, "if "+text(p.Cond))
			} else if i+1 < len(parents) && parents[i+1] == p.Else {
				parts = append(parts, "else "+text(p.Cond))
			}
		case *ast.SwitchStmt:
			if p.Tag != nil {
				parts = append(parts, "switch "+text(p.Tag))
			}
		case *ast.CaseClause:
			for _, key := range p.List {
				parts = append(parts, "case "+text(key))
			}
		case *ast.AssignStmt:
			for _, lhs := range p.Lhs {
				parts = append(parts, "assign "+text(lhs))
			}
		}
	}
	return strings.Join(append(parts, text(node)), " / ")
}

func scan(file *ast.File, pkg bindings) []site {
	rows := []site{}
	for _, decl := range file.Decls {
		env := make(bindings)
		for k, v := range pkg {
			env[k] = v
		}
		scope := "<package>"
		if fn, ok := decl.(*ast.FuncDecl); ok {
			scope = fn.Name.Name
			if fn.Recv != nil {
				scope = text(fn.Recv.List[0].Type) + "." + scope
			}
			ast.Inspect(fn, func(n ast.Node) bool { bind(env, n); return true })
		}
		var parents []ast.Node
		add := func(op, purpose string, node ast.Node) {
			if op == "" {
				op = "<dynamic>"
			}
			rows = append(rows, site{scope, op, purpose, location(parents, node)})
		}
		dispatch := func(expr ast.Expr, purpose string, strict bool, node ast.Node) {
			ops := env.resolve(expr, 0)
			if len(ops) == 0 && purpose == "frame" && env.isOp(expr) {
				for i := len(parents) - 1; i >= 2; i-- {
					arm, ok := parents[i].(*ast.CaseClause)
					sw, inSwitch := parents[i-2].(*ast.SwitchStmt)
					if ok && inSwitch && sw.Tag != nil && text(sw.Tag) == text(expr) {
						for _, key := range arm.List {
							ops = append(ops, env.resolve(key, 0)...)
						}
						break
					}
				}
			}
			if len(ops) == 0 && strict && !(purpose == "compare" && env.isOp(expr)) {
				switch scope {
				case "*Manager.dmRoster":
					add("dm-roster", purpose, node)
				case "*Manager.fetchAdmissionDescription":
					add("org-admission-fetch", purpose, node)
				default:
					add("<dynamic>", purpose, node)
				}
			}
			for _, op := range ops {
				if strict || op == "dm-roster" || op == "org-admission-fetch" || strings.HasSuffix(op, "-read") || strings.HasSuffix(op, "-description") {
					add(op, purpose, node)
				}
			}
		}
		ast.Inspect(decl, func(n ast.Node) bool {
			if n == nil {
				parents = parents[:len(parents)-1]
				return true
			}
			parents = append(parents, n)
			switch x := n.(type) {
			case *ast.SwitchStmt:
				for _, stmt := range x.Body.List {
					for _, e := range stmt.(*ast.CaseClause).List {
						dispatch(e, "switch", env.isOp(x.Tag), e)
					}
				}
			case *ast.BinaryExpr:
				if x.Op == token.EQL || x.Op == token.NEQ {
					if env.isOp(x.X) {
						dispatch(x.Y, "compare", true, x)
					} else if env.isOp(x.Y) {
						dispatch(x.X, "compare", true, x)
					} else {
						dispatch(x.Y, "compare", false, x)
						dispatch(x.X, "compare", false, x)
					}
				}
			case *ast.KeyValueExpr:
				key := text(x.Key)
				switch key {
				case "Op", `"op"`:
					dispatch(x.Value, "frame", true, x)
				case "Event", `"event"`:
					var endpoint ast.Node = x.Key
					for i := len(parents) - 2; i >= 0; i-- {
						if call, ok := parents[i].(*ast.CallExpr); ok {
							endpoint = call.Fun
							break
						}
					}
					dispatch(x.Value, "event", false, endpoint)
				default:
					dispatch(x.Key, "dispatch table", false, x)
				}
			case *ast.IndexExpr:
				if env.isOp(x.Index) {
					values := []ast.Expr{x.X}
					if id, ok := x.X.(*ast.Ident); ok {
						values = env[id.Name]
					}
					for _, value := range values {
						if table, ok := value.(*ast.CompositeLit); ok {
							for _, entry := range table.Elts {
								if kv, ok := entry.(*ast.KeyValueExpr); ok {
									dispatch(kv.Key, "lookup", true, kv)
								}
							}
						}
					}
				}
			case *ast.AssignStmt:
				for i, target := range x.Lhs {
					if i >= len(x.Rhs) {
						break
					}
					if field, ok := target.(*ast.SelectorExpr); ok && field.Sel.Name == "Op" {
						dispatch(x.Rhs[i], "assign", true, x)
					}
				}
			case *ast.CallExpr:
				for _, name := range env.targets(x.Fun, 0) {
					switch name {
					case "exchange", "exchangeVersion", "ExchangeRedemption":
						if len(x.Args) > 2 {
							dispatch(x.Args[2], name, true, x)
						} else {
							add("<dynamic>", name, x)
						}
					case "dial", "dialControl", "DialTCPPort", "dialTCPPort":
						add("<dial>", name, x)
					case "dmRoster", "publishDMRoster", "dispatchRoster":
						add("dm-roster", name, x)
					case "serveAdmissionDescription", "fetchAdmissionDescription":
						add("org-admission-fetch", name, x)
					case "admissionDescription", "AdmissionDescription", "SetAdmissionDescriptionProvider":
						switch scope {
						case "*Manager.publishDMRoster":
							add("dm-roster-read", name, x)
						case "*Manager.serveAdmissionDescription":
							add("org-admission-read", name, x)
						default:
							add("<callback>", name, x)
						}
					}
				}
			}
			return true
		})
	}
	return rows
}

func main() {
	var input map[string]string
	if err := json.NewDecoder(os.Stdin).Decode(&input); err != nil {
		log.Fatal(err)
	}
	files := map[string]*ast.File{}
	packages := map[string]bindings{}
	for path, source := range input {
		f, err := parser.ParseFile(token.NewFileSet(), path, source, parser.SkipObjectResolution)
		if err != nil {
			log.Fatal(err)
		}
		files[path] = f
		dir := filepath.Dir(path)
		if packages[dir] == nil {
			packages[dir] = bindings{}
		}
		for _, decl := range f.Decls {
			if gen, ok := decl.(*ast.GenDecl); ok {
				for _, spec := range gen.Specs {
					bind(packages[dir], spec)
				}
			}
		}
	}
	report := map[string][]site{}
	for path, f := range files {
		report[path] = scan(f, packages[filepath.Dir(path)])
	}
	if err := json.NewEncoder(os.Stdout).Encode(report); err != nil {
		log.Fatal(err)
	}
}
