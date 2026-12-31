ATTACH 'file:config/data.db?mode=ro' AS data;
.headers on
.mode column
WITH keywords AS (
 SELECT ti.imgid,t.name FROM tagged_images ti JOIN data.tags t ON t.id=ti.tagid
)
SELECT replace(replace(i.filename,'pyimgtag-interop-',''),'.jpg','') AS photo, (i.flags & 7) AS stars,
sum(k.name IN ('Events|Portugal 2026','People|Alice Marques','People|Bo Nilsson','Places|Portugal|Leiria|Óbidos','Tags|Nature|Coast|beach','Tags|castle','Tags|sunset')) AS paths,
sum(k.name IN ('Alice Marques','Bo Nilsson','Portugal 2026','beach','castle','sunset','Óbidos')) AS flat,
sum(k.name='Óbidos') AS city,
sum(k.name='Places|Portugal|Leiria|Óbidos') AS tree,
EXISTS(SELECT 1 FROM main.meta_data md WHERE md.id=i.id AND md.value='pyimgtag interop fixture: sunset over the castle at Obidos') AS caption
FROM images i LEFT JOIN keywords k ON i.id=k.imgid GROUP BY i.id ORDER BY i.filename;
.output tags.txt
.mode list
SELECT i.filename,t.name FROM images i JOIN tagged_images ti ON i.id=ti.imgid JOIN data.tags t ON t.id=ti.tagid ORDER BY 1,2;
