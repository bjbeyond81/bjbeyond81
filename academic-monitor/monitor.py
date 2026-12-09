"""Public academic API monitor. No paid services. Errors are not zero citations."""
import json, os, urllib.request, urllib.parse, datetime, time
from pathlib import Path
DOIS = ["10.5281/zenodo.24209866","10.5281/zenodo.24221577","10.5281/zenodo.24284935","10.5281/zenodo.24221578","10.5281/zenodo.24686385","10.5281/zenodo.24694350","10.17605/osf.io/yec62"]
def get(url):
    req=urllib.request.Request(url,headers={"User-Agent":"BJAcademicMonitor/1.0","Accept":"application/json"})
    with urllib.request.urlopen(req,timeout=25) as r:
        return json.load(r)
def run():
    rows=[]
    for doi in DOIS:
        d=urllib.parse.quote(doi,safe="")
        oa="https://api.openalex.org/works/https://doi.org/"+doi
        if os.getenv("OPENALEX_API_KEY"):
            oa+="?"+urllib.parse.urlencode({"api_key":os.environ["OPENALEX_API_KEY"]})
        urls={"OpenAlex":oa,"DataCite":"https://api.datacite.org/dois/"+d,"Crossref":"https://api.crossref.org/works/"+d,"Semantic Scholar":"https://api.semanticscholar.org/graph/v1/paper/DOI:"+d+"?fields=title,citationCount,citations.title,citations.externalIds","OpenAIRE":"https://api.openaire.eu/search/publications?"+urllib.parse.urlencode({"doi":doi,"format":"json"})}
        if doi.startswith("10.5281/zenodo."):
            urls["Zenodo"]="https://zenodo.org/api/records/"+doi.split(".")[-1]
        for source,url in urls.items():
            row={"doi":doi,"source":source,"status":"ok","citation_count":None}
            try:
                j=get(url)
                if source=="OpenAlex":
                    row.update(title=j.get("display_name"),citation_count=j.get("cited_by_count"),record_id=j.get("id"))
                    if row["citation_count"]:
                        q={"filter":"cites:"+j["id"].rsplit("/",1)[-1],"per-page":50}
                        if os.getenv("OPENALEX_API_KEY"): q["api_key"]=os.environ["OPENALEX_API_KEY"]
                        try:
                            row["citing_works"]=[{"title":w.get("display_name"),"doi":w.get("doi"),"id":w.get("id")} for w in get("https://api.openalex.org/works?"+urllib.parse.urlencode(q)).get("results",[])]
                        except Exception as e: row["citing_works_status"]=type(e).__name__
                elif source=="Crossref":
                    m=j["message"];row.update(title=m.get("title"),citation_count=m.get("is-referenced-by-count"))
                elif source=="DataCite":
                    a=j["data"]["attributes"];row.update(title=a.get("titles"),citation_count=a.get("citationCount"),related_identifiers=a.get("relatedIdentifiers",[]))
                    row["incoming_citations"]=[]
                    links=j["data"].get("relationships",{}).get("citations",{}).get("data")
                    if links is None:
                        row["incoming_status"]="not returned"
                    else:
                        for link in links:
                            identifier=link.get("id","")
                            item={"doi":identifier}
                            try:
                                meta=get("https://api.datacite.org/dois/"+urllib.parse.quote(identifier,safe=""))["data"]["attributes"]
                                item.update(titles=meta.get("titles"),creators=meta.get("creators"),publisher=meta.get("publisher"))
                            except Exception as e: item["metadata_error"]=type(e).__name__
                            row["incoming_citations"].append(item)
                        row["incoming_status"]="returned"
                    row["incoming_ids_count"]=len(row["incoming_citations"])
                elif source=="Semantic Scholar":
                    row.update(title=j.get("title"),citation_count=j.get("citationCount"),citing_works=j.get("citations",[]))
                elif source=="Zenodo":
                    row.update(title=j.get("metadata",{}).get("title"),stats=j.get("stats"))
                else:
                    row["record"]=j
            except Exception as e:
                row.update(status="unavailable",error=type(e).__name__,http_status=getattr(e,"code",None))
            rows.append(row);time.sleep(1.2)
    result={"checked_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"note":"Counts are provider-specific, not additive. Independence requires manual review; null means unknown. Concept/version DOIs may overlap.","results":rows}
    Path("academic-report.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
    lines=["# Academic citation monitor",result["checked_at"],result["note"],"","| DOI | Source | Status | Citation count |","|---|---|---|---|"]
    for r in rows:
        lines.append("| {} | {} | {} | {} |".format(r["doi"],r["source"],r["status"],r["citation_count"] if r["citation_count"] is not None else "Unknown"))
    Path("academic-report.md").write_text("\n".join(lines)+"\n")
if __name__=="__main__":run()
