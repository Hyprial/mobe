// Parse only. Unknown expressions at control boundaries are opaque, not free.
package main

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"go/types"
	"log"
	"os"
	"strconv"
	"strings"
)

var ports = map[string]string{
	"dmRoster": "dm-roster", "publishDMRoster": "dm-roster", "dispatchRoster": "dm-roster",
	"fetchAdmissionDescription": "org-admission-fetch", "serveAdmissionDescription": "org-admission-fetch",
	"exchange": "<exchange>", "exchangeVersion": "<exchange>", "dial": "<dial>",
	"dialControl": "<dial>", "DialTCPPort": "<dial>", "dialTCPPort": "<dial>",
	"SetAdmissionDescriptionProvider": "<callback>", "admissionDescription": "<callback>",
}

func operation(e ast.Expr) string {
	if obj, ok := e.(*ast.CompositeLit); ok {
		for _, item := range obj.Elts {
			if kv, ok := item.(*ast.KeyValueExpr); ok && types.ExprString(kv.Key) == "Op" {
				return operation(kv.Value)
			}
		}
	}
	if v, err := strconv.Unquote(types.ExprString(e)); err == nil && v != "" {
		return v
	}
	known := map[string]string{
		"dmRosterOp": "dm-roster", "admissionFetchOp": "org-admission-fetch",
		"previewOp": "invite-preview-v1", "confirmOp": "invite-confirm-v1",
		"projectOp": "invite-project-v1", "invalidateOp": "invite-invalidate-v1",
	}
	if op := known[types.ExprString(e)]; op != "" {
		return op
	}
	return "<dynamic>"
}

func field(e ast.Expr) bool {
	s := types.ExprString(e)
	return s == "op" || strings.HasSuffix(s, ".Op")
}

func main() {
	var sources map[string]string
	if err := json.NewDecoder(os.Stdin).Decode(&sources); err != nil {
		log.Fatal(err)
	}
	out := map[string][][4]string{}
	for path, source := range sources {
		file, err := parser.ParseFile(token.NewFileSet(), path, source, parser.SkipObjectResolution)
		if err != nil {
			log.Fatal(err)
		}
		out[path] = [][4]string{}
		stack := []string{"<package>"}
		ast.Inspect(file, func(n ast.Node) bool {
			if n == nil {
				stack = stack[:len(stack)-1]
				return true
			}
			scope := stack[len(stack)-1]
			add := func(op, purpose string, expr ast.Expr) {
				out[path] = append(out[path], [4]string{scope, op, purpose, types.ExprString(expr)})
			}
			switch x := n.(type) {
			case *ast.FuncDecl:
				scope = x.Name.Name
				if x.Recv != nil {
					scope = types.ExprString(x.Recv.List[0].Type) + "." + scope
				}
			case *ast.ForStmt, *ast.RangeStmt:
				scope += "/loop"
			case *ast.SwitchStmt:
				if x.Tag != nil && field(x.Tag) {
					for _, arm := range x.Body.List {
						for _, e := range arm.(*ast.CaseClause).List {
							add(operation(e), "switch", e)
						}
					}
				}
			case *ast.BinaryExpr:
				if (x.Op == token.EQL || x.Op == token.NEQ) && field(x.X) {
					add(operation(x.Y), "compare", x)
				}
			case *ast.KeyValueExpr:
				if key := types.ExprString(x.Key); key == "Op" || key == `"op"` {
					add(operation(x.Value), "frame", x.Value)
				}
			case *ast.BasicLit:
				if v, err := strconv.Unquote(x.Value); err == nil && (strings.HasSuffix(v, "-read") || strings.HasSuffix(v, "-description")) {
					add(v, "event", x)
				}
			case *ast.CallExpr:
				parts := strings.Split(types.ExprString(x.Fun), ".")
				name := parts[len(parts)-1]
				if op := ports[name]; op != "" {
					if op == "<exchange>" && len(x.Args) > 2 {
						op = operation(x.Args[2])
					}
					add(op, name, x)
				}
			}
			stack = append(stack, scope)
			return true
		})
	}
	if err := json.NewEncoder(os.Stdout).Encode(out); err != nil {
		log.Fatal(err)
	}
}
